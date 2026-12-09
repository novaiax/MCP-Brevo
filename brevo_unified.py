"""NovaiaWeb Brevo extension. Only fixed Brevo paths are reachable."""
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from base64 import urlsafe_b64encode, urlsafe_b64decode
from contextlib import closing
from hashlib import sha256
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from mcp.types import ToolAnnotations
from pydantic import StrictBool
from starlette.responses import JSONResponse

BASE = "https://api.brevo.com/v3"
EMAIL = re.compile(r"^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$")
MAX_PREPARATION_LENGTH = 160000
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
PREP = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True)
# Named, closed operations (no arbitrary API URL or forwarded auth headers).
# A path with {id} accepts a numeric or safe opaque identifier.
CATALOG = {
    "senders.list": ("GET", "/senders"),
    "domains.list": ("GET", "/senders/domains"),
    "contacts.attributes": ("GET", "/contacts/attributes"),
    "contacts.folders": ("GET", "/contacts/folders"),
    "contacts.import": ("POST", "/contacts/import"),
    "email.blocked_domains": ("GET", "/smtp/blockedDomains"),
    "email.template": ("GET", "/smtp/templates/{id}"),
    "email.templates": ("GET", "/smtp/templates"),
    "email.template.create": ("POST", "/smtp/templates"),
    "email.template.update": ("PUT", "/smtp/templates/{id}"),
    "email.template.delete": ("DELETE", "/smtp/templates/{id}"),
    "email.campaigns": ("GET", "/emailCampaigns"),
    "email.campaign": ("GET", "/emailCampaigns/{id}"),
    "email.campaign.create": ("POST", "/emailCampaigns"),
    "email.campaign.update": ("PUT", "/emailCampaigns/{id}"),
    "email.campaign.delete": ("DELETE", "/emailCampaigns/{id}"),
    "sms.campaigns": ("GET", "/smsCampaigns"),
    "sms.campaign.create": ("POST", "/smsCampaigns"),
    "sms.campaign.update": ("PUT", "/smsCampaigns/{id}"),
    "sms.campaign.delete": ("DELETE", "/smsCampaigns/{id}"),
    "sms.statistics": ("GET", "/transactionalSMS/statistics/aggregatedReport"),
    "sms.send": ("POST", "/transactionalSMS/sms"),
    "conversations.message": ("GET", "/conversations/messages/{id}"),
    "conversations.message.send": ("POST", "/conversations/messages"),
    "webhook.get": ("GET", "/webhooks/{id}"),
    "webhooks.list": ("GET", "/webhooks"),
    "webhook.create": ("POST", "/webhooks"),
    "webhook.update": ("PUT", "/webhooks/{id}"),
    "webhook.delete": ("DELETE", "/webhooks/{id}"),
    "ecommerce.orders": ("GET", "/orders"),
    "ecommerce.order.create": ("POST", "/orders/status"),
    "ecommerce.products": ("GET", "/products"),
    "ecommerce.categories": ("GET", "/categories"),
    "ecommerce.category": ("GET", "/categories/{id}"),
    "ecommerce.category.create": ("POST", "/categories"),
    "ecommerce.category.update": ("PUT", "/categories/{id}"),
    "ecommerce.product": ("GET", "/products/{id}"),
    "ecommerce.product.create": ("POST", "/products"),
    "ecommerce.product.update": ("PUT", "/products/{id}"),
    "crm.deals": ("GET", "/crm/deals"),
    "crm.companies": ("GET", "/companies"),
    "crm.tasks": ("GET", "/crm/tasks"),
    "crm.deal": ("GET", "/crm/deals/{id}"),
    "crm.deal.create": ("POST", "/crm/deals"),
    "crm.deal.update": ("PATCH", "/crm/deals/{id}"),
    "crm.deal.delete": ("DELETE", "/crm/deals/{id}"),
    "crm.company": ("GET", "/companies/{id}"),
    "crm.company.create": ("POST", "/companies"),
    "crm.company.update": ("PATCH", "/companies/{id}"),
    "crm.company.delete": ("DELETE", "/companies/{id}"),
    "crm.task": ("GET", "/crm/tasks/{id}"),
    "crm.task.create": ("POST", "/crm/tasks"),
    "crm.task.update": ("PATCH", "/crm/tasks/{id}"),
    "crm.task.delete": ("DELETE", "/crm/tasks/{id}"),
    "crm.pipelines": ("GET", "/crm/pipeline/details/all"),
    "whatsapp.campaigns": ("GET", "/whatsappCampaigns"),
    "whatsapp.campaign": ("GET", "/whatsappCampaigns/{id}"),
    "whatsapp.templates": ("GET", "/whatsappCampaigns/template-list"),
    "whatsapp.send": ("POST", "/whatsapp/sendMessage"),
    "whatsapp.statistics": ("GET", "/whatsapp/statistics/events"),
    "events.create": ("POST", "/events"),
    "inbound.events": ("GET", "/inbound/events"),
    "inbound.event": ("GET", "/inbound/events/{id}"),
    "enterprise.account": ("GET", "/corporate/masterAccount"),
    "enterprise.subaccounts": ("GET", "/corporate/subAccount"),
}

def enabled(name):
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}

def b64(data):
    return urlsafe_b64encode(data).decode().rstrip("=")

def unb64(text):
    return urlsafe_b64decode(text + "=" * ((-len(text)) % 4))

def canonical(obj):
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()

def sign(obj):
    key = os.environ.get("MCP_BREVO_APPROVAL_SECRET", "")
    if len(key) < 32:
        raise ValueError("MCP_BREVO_APPROVAL_SECRET doit être configuré côté serveur (32 caractères minimum).")
    return hmac.digest(key.encode(), canonical(obj), "sha256")

def issue(draft):
    stamped = {**draft, "expires": int(time.time()) + 900}
    token = b64(canonical(stamped)) + "." + b64(sign(stamped))
    if len(token) > MAX_PREPARATION_LENGTH:
        raise ValueError("Brouillon trop volumineux.")
    return token

def verify(token):
    try:
        if len(token) > MAX_PREPARATION_LENGTH:
            raise ValueError
        data, signature = token.split(".", 1)
        obj = json.loads(unb64(data))
        if not hmac.compare_digest(unb64(signature), sign(obj)) or obj["expires"] < time.time():
            raise ValueError
        return obj
    except (ValueError, KeyError, TypeError):
        raise ValueError("Brouillon invalide ou expiré. Préparez un nouveau brouillon.") from None

def claim(draft):
    # Exclude token expiry so previewing the same exact action does not defeat deduplication.
    action = {k: v for k, v in draft.items() if k != "expires"}
    key = sha256(canonical(action)).hexdigest()
    filename = os.environ.get("MCP_BREVO_STATE", "")
    if not filename:
        raise ValueError("Registre d’envoi MCP_BREVO_STATE non configuré. Aucune action externe effectuée.")
    path = Path(filename)
    if not path.is_absolute():
        raise ValueError("MCP_BREVO_STATE doit être un chemin absolu sur un volume persistant.")
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("CREATE TABLE IF NOT EXISTS actions (key TEXT PRIMARY KEY, created_at INTEGER NOT NULL)")
        cur = con.execute("INSERT OR IGNORE INTO actions VALUES (?, ?)", (key, int(time.time())))
        if cur.rowcount != 1:
            raise ValueError("Action identique déjà tentée. Vérifiez le journal Brevo avant toute nouvelle action.")
    return key

async def request(method, path, *, params=None, payload=None):
    key = os.environ.get("BREVO_API_KEY", "")
    if not key:
        raise ValueError("La connexion Brevo n’est pas configurée pour ce serveur.")
    headers = {"api-key": key, "accept": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            response = await client.request(method, BASE + path, headers=headers, params=params, json=payload)
    except httpx.RequestError:
        raise ValueError("Réponse Brevo indisponible. Pour une écriture, vérifiez l’historique avant de réessayer.") from None
    if not response.is_success:
        raise ValueError(f"Brevo a refusé la demande (HTTP {response.status_code}).")
    if not response.content:
        return {"accepted": True, "http_status": response.status_code}
    try:
        return scrub(response.json())
    except ValueError:
        raise ValueError("Brevo n’a pas renvoyé un résultat JSON exploitable.") from None

def scrub(value):
    """Do not surface auth material returned in account/automation configuration."""
    if isinstance(value, dict):
        return {key: ("[masked]" if re.search(r"password|secret|token|apikey|authorization|^headers$", re.sub(r"[-_]", "", key), re.I) else scrub(val))
                for key, val in value.items()}
    if isinstance(value, list):
        return [scrub(x) for x in value]
    return value

def required_email(email):
    email = email.strip()
    if len(email) > 254 or not EMAIL.fullmatch(email):
        raise ValueError("Adresse email invalide.")
    return email

def render_email_contents(text: str, links: list[dict] | None) -> tuple[str, str]:
    if links is not None and len(links) > 5:
        raise ValueError("Cinq liens maximum par message.")

    text_links = []
    html_links = []
    for link in links or []:
        url, label = link.get("url"), link.get("label")
        if not isinstance(url, str) or not 1 <= len(url) <= 2048 or any(
            char.isspace() or ord(char) < 32 or char in "\\\x7f" for char in url
        ):
            raise ValueError("Adresse du lien HTTPS invalide.")
        try:
            parsed = urlsplit(url)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                    or parsed.port == 0):
                raise ValueError
        except ValueError:
            raise ValueError("Adresse du lien HTTPS invalide.") from None

        if not isinstance(label, str) or not label.strip() or len(label) > 160 or any(
            ord(char) < 32 or char in "\x7f\x85\u2028\u2029" for char in label
        ):
            raise ValueError("Libellé du lien invalide.")

        text_links.append(f"{label} : {url}")
        html_links.append(f'<a href="{escape(url)}">{escape(label)}</a>')

    html = escape(text).replace("\n", "<br>")
    if text_links:
        text += "\n\n" + "\n".join(text_links)
        html += "<br><br>" + "<br>".join(html_links)
    return text, f"<html><body>{html}</body></html>"

def auth_app(app):
    """Pure ASGI gateway: HTTP and SSE share the same auth boundary; no forwarded identity headers."""
    async def gateway(scope, receive, send):
        if scope["type"] == "http":
            expected = os.environ.get("MCP_BREVO_BEARER_TOKEN", "")
            supplied = [value for key, value in scope.get("headers", []) if key.lower() == b"authorization"]
            if len(expected) < 32:
                return await JSONResponse({"error": "Jeton serveur non configuré."}, status_code=503)(scope, receive, send)
            if len(supplied) != 1 or not hmac.compare_digest(supplied[0], b"Bearer " + expected.encode()):
                return await JSONResponse({"error": "Authentification requise."}, status_code=401,
                                          headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
        return await app(scope, receive, send)
    return gateway

def register(mcp):
    @mcp.tool(annotations=READ)
    async def brevo_capabilities() -> dict:
        """Liste les opérations de ce serveur. Aucun appel réseau, aucune donnée Brevo."""
        return {"operations": {name: method for name, (method, _) in CATALOG.items()},
                "tracked_sending_enabled": True,
                "recipient_restriction": False,
                "pixel_tracking_consent_confirmed": enabled("BREVO_PIXEL_TRACKING_CONSENT_CONFIRMED"),
                "opening_detection_guaranteed": False,
                "supports_same_thread": False}

    @mcp.tool(annotations=PREP)
    async def preview_tracked_email(to: str, subject: str, text: str, sender_email: str = "",
                                    reference_suivi: str = "", same_thread_required: bool = False,
                                    links: list[dict] | None = None,
                                    pixel_tracking_consent: StrictBool | None = None) -> dict:
        """Prépare un envoi unique et jusqu’à cinq liens HTTPS ({url, label}).

        Montrez le brouillon exact et obtenez l’accord avant d’appeler send_prepared.
        Le consentement au suivi confirmé par le propriétaire dans la configuration est
        appliqué automatiquement : ne pas le redemander pour chaque destinataire.
        Le paramètre optionnel remplace le consentement au suivi nominatif pour ce message.
        Aucun test préalable de suivi ni liste de destinataires n'est requis pour l'envoi.
        """
        to = required_email(to)
        sender_email = required_email(sender_email or os.environ.get("DEFAULT_SENDER_EMAIL", ""))
        if not subject.strip() or len(subject) > 250 or any(c in subject for c in "\r\n"):
            raise ValueError("Objet invalide.")
        if not text.strip() or len(text) > 12000:
            raise ValueError("Corps du message absent ou trop long.")
        if same_thread_required:
            raise ValueError("Brevo ne garantit pas une réponse dans le même fil via cet envoi. Brouillon non armé.")
        text_content, html_content = render_email_contents(text, links)
        recipient = {"email": to}
        consent = (enabled("BREVO_PIXEL_TRACKING_CONSENT_CONFIRMED") if pixel_tracking_consent is None
                   else pixel_tracking_consent)
        if consent is True or pixel_tracking_consent is False:
            recipient["contactPixelTrackingConsent"] = consent
        payload = {"sender": {"email": sender_email, "name": os.environ.get("DEFAULT_SENDER_NAME", "NovaiaWeb")},
                   "to": [recipient], "subject": subject, "textContent": text_content, "htmlContent": html_content}
        draft = {"kind": "tracked_email", "body": payload, "reference_suivi": reference_suivi.strip()[:300]}
        return {"draft": payload, "new_message": True, "tracked_sending_enabled": True,
                "recipient_restriction": False,
                "pixel_tracking_consent_confirmed": consent,
                "opening_detection_guaranteed": False,
                "preparation_id": issue(draft), "expires_in_seconds": 900, "sent": False}

    @mcp.tool(annotations=READ)
    async def email_event_report(message_id: str, days: int = 7) -> dict:
        """Lit le journal du message exact. Une ouverture enregistrée ne prouve pas une lecture humaine."""
        if not message_id.strip() or len(message_id) > 250 or not 1 <= days <= 30:
            raise ValueError("Identifiant ou période invalide.")
        rows = await request("GET", "/smtp/statistics/events",
                             params={"messageId": message_id, "days": days, "limit": 50})
        events = rows.get("events", [])
        if any(not isinstance(row, dict) for row in events):
            raise ValueError("Format des événements inattendu.")
        filtered = [row for row in events if str(row.get("messageId", "")).strip("<>") == message_id.strip("<>")]
        return {"message_id": message_id, "events": filtered,
                "note": "Un événement d’ouverture ne prouve pas qui a lu le mail. Aucune ligne ne prouve pas une absence d’ouverture."}

    @mcp.tool(annotations=READ)
    async def brevo_read(operation: str, identifier: int | str | None = None,
                         limit: int = 20, offset: int = 0) -> dict:
        """Lit une opération du catalogue. Pas de passerelle HTTP générique."""
        method, path = resolve(operation, identifier)
        if method != "GET" or not 1 <= limit <= 50 or offset < 0:
            raise ValueError("Lecture ou pagination invalide.")
        unpaged = {"senders.list", "domains.list", "contacts.attributes", "webhooks.list"}
        return await request("GET", path, params=None if operation in unpaged or identifier is not None else {"limit": limit, "offset": offset})

    @mcp.tool(annotations=PREP)
    async def preview_brevo_write(operation: str, identifier: int | str | None = None,
                                  body: dict | None = None) -> dict:
        """Prévisualise une écriture du catalogue; ne contacte pas Brevo. Validation humaine explicite avant exécution."""
        method, path = resolve(operation, identifier)
        if method == "GET" or len(canonical(body)) > 48000:
            raise ValueError("Opération d’écriture ou taille invalide.")
        draft = {"kind": "catalog_write", "operation": operation, "identifier": identifier,
                 "method": method, "path": path, "body": body}
        return {"draft": draft, "preparation_id": issue(draft), "expires_in_seconds": 900, "executed": False}

    @mcp.tool(annotations=WRITE)
    async def send_prepared(preparation_id: str, approved: bool) -> dict:
        """Exécute le brouillon exact uniquement après accord explicite de l’utilisateur. Ne pas répéter en cas d’incertitude."""
        if approved is not True:
            raise ValueError("Accord explicite requis.")
        draft = verify(preparation_id)
        if draft["kind"] == "tracked_email":
            senders = (await request("GET", "/senders")).get("senders", [])
            address = draft["body"]["sender"]["email"].casefold()
            if not any(x.get("active") is True and str(x.get("email", "")).casefold() == address for x in senders):
                raise ValueError("Expéditeur non actif dans Brevo. Aucun envoi.")
            key = claim(draft)
            result = await request("POST", "/smtp/email", payload={
                **draft["body"], "headers": {"IdempotencyKey": key}})
            if not result.get("messageId"):
                raise ValueError("Brevo n’a pas fourni d’identifiant. Vérifiez le journal, ne renvoyez pas.")
            return {"accepted_by_brevo": True, "message_id": result["messageId"],
                    "delivered": None, "opening_recorded": None, "tracking_verification": "email_event_report"}
        if draft["kind"] != "catalog_write" or not enabled("MCP_BREVO_EXTENDED_WRITES"):
            raise ValueError("Les écritures de ce module ne sont pas activées.")
        method, path = resolve(draft["operation"], draft["identifier"])
        if method == "GET" or (method, path) != (draft["method"], draft["path"]):
            raise ValueError("Opération modifiée ou indisponible.")
        claim(draft)
        return await request(method, path, payload=draft["body"])

def resolve(operation, identifier):
    if operation not in CATALOG:
        raise ValueError("Opération non exposée. Consultez brevo_capabilities.")
    method, path = CATALOG[operation]
    if "{id}" in path:
        if not isinstance(identifier, (int, str)) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", str(identifier)):
            raise ValueError("Identifiant Brevo invalide.")
        path = path.replace("{id}", quote(str(identifier), safe=""))
    elif identifier is not None:
        raise ValueError("Cette opération ne prend pas d’identifiant.")
    return method, path
