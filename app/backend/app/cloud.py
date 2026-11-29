"""Azure adapters, with local fallbacks when CLOUD_PROVIDER=local.

Auth is always DefaultAzureCredential: on AKS that's Workload Identity
(federated service account), so there are no keys or connection strings.
"""
import json
import logging
from datetime import datetime, timezone

from .config import env, settings
from .local_adapters import LocalStorage, Message, RedisQueue

log = logging.getLogger(__name__)
AZURE = settings.provider == "azure"

_credential = None


def credential():
    global _credential
    if _credential is None:
        from azure.identity import DefaultAzureCredential
        _credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    return _credential


# ---------- Blob Storage ----------
class BlobStorage:
    def __init__(self):
        from azure.storage.blob import BlobServiceClient, ContentSettings
        self._cs = ContentSettings
        service = BlobServiceClient(account_url=env("STORAGE_ACCOUNT_URL"), credential=credential())
        self.container = service.get_container_client(env("STORAGE_CONTAINER", "voice-notes"))

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.container.upload_blob(key, data, overwrite=True,
                                   content_settings=self._cs(content_type=content_type))

    def get(self, key: str) -> bytes:
        return self.container.download_blob(key).readall()

    def delete(self, key: str) -> None:
        self.container.delete_blob(key, delete_snapshots="include")


# ---------- Service Bus queue (dead-lettering is built in: maxDeliveryCount) ----------
class ServiceBusQueue:
    def __init__(self):
        from azure.servicebus import ServiceBusClient, ServiceBusMessage
        self._msg = ServiceBusMessage
        self.client = ServiceBusClient(fully_qualified_namespace=env("SERVICEBUS_NAMESPACE"),
                                       credential=credential())
        self.name = env("SERVICEBUS_QUEUE", "voice-notes")
        self._sender = None
        self._receiver = None

    def send(self, body: dict) -> bool:
        if self._sender is None:
            self._sender = self.client.get_queue_sender(self.name)
        self._sender.send_messages(self._msg(json.dumps(body), content_type="application/json"))
        return True

    def receive(self, wait_seconds: int = 10) -> list[Message]:
        if self._receiver is None:
            self._receiver = self.client.get_queue_receiver(self.name)
        out = []
        for m in self._receiver.receive_messages(max_message_count=5, max_wait_time=wait_seconds):
            out.append(Message(body=json.loads(str(m)),
                               ack=lambda m=m: self._receiver.complete_message(m),
                               nack=lambda m=m: self._receiver.abandon_message(m)))
        return out


# ---------- Azure OpenAI (Entra auth, no API key) ----------
_aoai = None


def _openai():
    global _aoai
    if _aoai is None:
        from azure.identity import get_bearer_token_provider
        from openai import AzureOpenAI
        _aoai = AzureOpenAI(
            azure_endpoint=env("AZURE_OPENAI_ENDPOINT"),
            api_version=env("AZURE_OPENAI_API_VERSION", "2024-10-21"),
            azure_ad_token_provider=get_bearer_token_provider(
                credential(), "https://cognitiveservices.azure.com/.default"),
        )
    return _aoai


def transcribe(filename: str, data: bytes, content_type: str) -> str | None:
    if content_type.startswith("text/"):
        return data.decode("utf-8", errors="replace")   # handy for testing without audio
    deployment = env("AZURE_OPENAI_TRANSCRIBE_DEPLOYMENT")
    if not (AZURE and deployment):
        return None
    result = _openai().audio.transcriptions.create(model=deployment, file=(filename, data, content_type))
    return result.text


def llm_json(system_prompt: str, user_text: str) -> str | None:
    deployment = env("AZURE_OPENAI_CHAT_DEPLOYMENT")
    if not (AZURE and deployment):
        return None
    resp = _openai().chat.completions.create(
        model=deployment,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_text}],
    )
    return resp.choices[0].message.content


# ---------- Email: Azure Communication Services ----------
def send_email(to: list[str], subject: str, text: str) -> None:
    endpoint, sender = env("ACS_ENDPOINT"), env("ACS_SENDER")
    to = [t for t in to if t]
    if not (AZURE and endpoint and sender and to):
        log.info("notification", extra={"to": to, "subject": subject, "body": text})
        return
    from azure.communication.email import EmailClient
    client = EmailClient(endpoint, credential())
    client.begin_send({
        "senderAddress": sender,
        "recipients": {"to": [{"address": a} for a in to]},
        "content": {"subject": subject, "plainText": text},
    })


# ---------- Activity feed: Cosmos DB (partition key /circleId) ----------
_cosmos = None


def _cosmos_container():
    global _cosmos
    if _cosmos is None:
        from azure.cosmos import CosmosClient
        client = CosmosClient(env("COSMOS_ENDPOINT"), credential=credential())
        _cosmos = client.get_database_client(env("COSMOS_DATABASE", "carecircle")) \
                        .get_container_client(env("COSMOS_CONTAINER", "activity"))
    return _cosmos


def cosmos_enabled() -> bool:
    return AZURE and bool(env("COSMOS_ENDPOINT"))


def cosmos_add(circle_id: str, user_id: str, event: str, detail: dict) -> None:
    import uuid
    _cosmos_container().create_item({
        "id": str(uuid.uuid4()), "circleId": circle_id, "userId": user_id, "event": event,
        "detail": detail, "ts": datetime.now(timezone.utc).isoformat(),
    })


def cosmos_list(circle_id: str, limit: int = 50) -> list[dict]:
    items = _cosmos_container().query_items(
        "SELECT TOP @n c.userId, c.event, c.detail, c.ts FROM c WHERE c.circleId = @c ORDER BY c.ts DESC",
        parameters=[{"name": "@n", "value": limit}, {"name": "@c", "value": circle_id}],
        partition_key=circle_id,
    )
    return list(items)


def storage():
    return BlobStorage() if AZURE else LocalStorage(settings.local_storage_dir)


_queue = None


def queue():
    global _queue
    if _queue is None:
        _queue = ServiceBusQueue() if AZURE else RedisQueue(settings.redis_url, settings.queue_name)
    return _queue
