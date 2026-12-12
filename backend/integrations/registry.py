"""Integration kind catalog and adapter registry."""

from __future__ import annotations

import dataclasses
import json
import math
import re
from typing import Any

from backend.integrations.base import IntegrationAdapter, IntegrationFieldSpec


@dataclasses.dataclass(frozen=True)
class IntegrationKind:
    kind: str
    label: str
    supports_base_url: bool
    auth_types: tuple[str, ...]


_KINDS = {
    item.kind: item
    for item in (
        IntegrationKind("github", "GitHub", True, ("pat", "app")),
        IntegrationKind("gitlab", "GitLab", True, ("pat", "oauth")),
        IntegrationKind("gitea", "Gitea", True, ("pat",)),
        IntegrationKind("bitbucket", "Bitbucket", True, ("pat", "oauth")),
        IntegrationKind("azure_devops", "Azure DevOps", True, ("pat", "oauth")),
        IntegrationKind("jira", "Jira", True, ("pat", "oauth", "basic")),
        IntegrationKind("confluence", "Confluence", True, ("pat", "oauth", "basic")),
        IntegrationKind("servicenow", "ServiceNow", True, ("oauth", "basic")),
        IntegrationKind("linear", "Linear", False, ("api_key", "oauth")),
        IntegrationKind("notion", "Notion", False, ("api_key", "oauth")),
        IntegrationKind("google_docs", "Google Docs", False, ("oauth", "custom")),
        IntegrationKind("jenkins", "Jenkins", True, ("basic", "pat")),
        IntegrationKind("circleci", "CircleCI", True, ("api_key",)),
        IntegrationKind("azure_pipelines", "Azure Pipelines", True, ("pat", "oauth")),
        IntegrationKind("terraform_cloud", "Terraform Cloud", True, ("api_key",)),
        IntegrationKind("argocd", "Argo CD", True, ("pat", "oauth")),
        IntegrationKind("ansible", "Ansible Automation", True, ("pat", "basic")),
        IntegrationKind("statuspage", "Statuspage", True, ("api_key",)),
        IntegrationKind("sentry", "Sentry", True, ("pat", "oauth")),
        IntegrationKind("newrelic", "New Relic", False, ("api_key",)),
        IntegrationKind("splunk", "Splunk", True, ("pat", "basic")),
        IntegrationKind("kubernetes", "Kubernetes", True, ("pat", "custom")),
        IntegrationKind("zendesk", "Zendesk", True, ("basic", "oauth")),
        IntegrationKind("freshservice", "Freshservice", True, ("api_key",)),
        IntegrationKind("asana", "Asana", False, ("pat", "oauth")),
        IntegrationKind(
            "custom", "Custom HTTP", True, ("none", "pat", "api_key", "basic", "custom")
        ),
    )
}
_ADAPTERS: dict[str, IntegrationAdapter] = {}

_BASE_URL_METADATA: dict[str, tuple[str, str]] = {
    "github": (
        "Hosted default: https://api.github.com. For Enterprise Server, enter its API base or instance root.",
        "https://api.github.com",
    ),
    "gitlab": (
        "Hosted default: https://gitlab.com/api/v4. For self-managed GitLab, enter its API base or instance root.",
        "https://gitlab.example.com/api/v4",
    ),
    "gitea": (
        "Required: your Gitea instance URL or API v1 base.",
        "https://gitea.example.com",
    ),
    "bitbucket": (
        "Cloud uses https://api.bitbucket.org/2.0 by default. For Data Center, enter the instance root or REST API base.",
        "https://api.bitbucket.org/2.0",
    ),
    "azure_devops": (
        "Leave blank for Azure DevOps Services, or enter the collection URL for a self-hosted deployment.",
        "https://dev.azure.com/acme",
    ),
    "jira": (
        "Required: your Jira Cloud site or on-premises instance URL.",
        "https://acme.atlassian.net",
    ),
    "confluence": (
        "Required: your Confluence Cloud site or on-premises instance URL.",
        "https://acme.atlassian.net/wiki",
    ),
    "servicenow": (
        "Required: your ServiceNow instance URL.",
        "https://acme.service-now.com",
    ),
    "jenkins": (
        "Required: the Jenkins controller URL.",
        "https://jenkins.example.com",
    ),
    "circleci": (
        "Uses https://circleci.com/api/v2 by default. Enter a CircleCI Server API base when self-hosted.",
        "https://circleci.com/api/v2",
    ),
    "azure_pipelines": (
        "Leave blank for Azure DevOps Services, or enter the collection URL for a self-hosted deployment.",
        "https://dev.azure.com/acme",
    ),
    "terraform_cloud": (
        "Uses https://app.terraform.io/api/v2 by default. Enter a Terraform Enterprise API v2 base when self-hosted.",
        "https://app.terraform.io/api/v2",
    ),
    "argocd": (
        "Required: the Argo CD server URL.",
        "https://argocd.example.com",
    ),
    "ansible": (
        "Required: the AWX or Ansible Automation Controller URL.",
        "https://controller.example.com",
    ),
    "statuspage": (
        "Uses https://api.statuspage.io/v1 by default.",
        "https://api.statuspage.io/v1",
    ),
    "sentry": (
        "Enter the Sentry API base for a self-hosted deployment; leave blank for hosted Sentry.",
        "https://sentry.io/api/0",
    ),
    "splunk": (
        "Required for an outbound Splunk adapter: the Splunk management API base.",
        "https://splunk.example.com:8089",
    ),
    "kubernetes": (
        "Required: the Kubernetes API server URL.",
        "https://cluster.example.com:6443",
    ),
    "zendesk": (
        "Required: your Zendesk subdomain URL.",
        "https://acme.zendesk.com",
    ),
    "freshservice": (
        "Required: your Freshservice portal URL.",
        "https://acme.freshservice.com",
    ),
    "custom": (
        "Required: the HTTP endpoint root that OpsMender should probe.",
        "https://service.example.com",
    ),
}


def _credential(
    name: str,
    label: str,
    *,
    required: bool = True,
    kind: str = "secret",
    helper: str | None = None,
    placeholder: str | None = None,
    doc_url: str | None = None,
    default=None,
) -> IntegrationFieldSpec:
    return IntegrationFieldSpec(
        name=name,
        label=label,
        kind=kind,  # type: ignore[arg-type]
        group="credentials",
        required=required,
        helper=helper,
        placeholder=placeholder,
        doc_url=doc_url,
        default=default,
    )


def _config(
    name: str,
    label: str,
    *,
    required: bool = False,
    kind: str = "text",
    helper: str | None = None,
    placeholder: str | None = None,
    doc_url: str | None = None,
    options: tuple[tuple[str, str], ...] = (),
    default=None,
) -> IntegrationFieldSpec:
    return IntegrationFieldSpec(
        name=name,
        label=label,
        kind=kind,  # type: ignore[arg-type]
        group="config",
        required=required,
        helper=helper,
        placeholder=placeholder,
        doc_url=doc_url,
        options=options,
        default=default,
    )


TOKEN = _credential("token", "Token")
ACCESS_TOKEN = _credential("access_token", "Access token")
API_KEY = _credential("api_key", "API key")
USERNAME = _credential("username", "Username", kind="text")
PASSWORD = _credential("password", "Password")
EMAIL = _credential("email", "Email", kind="text")
API_TOKEN = _credential("api_token", "API token")
CA_CERT = _credential(
    "ca_cert",
    "CA certificate",
    kind="textarea",
    required=False,
    placeholder="-----BEGIN CERTIFICATE-----",
    helper=(
        "Optional: the PEM certificate of the authority that signed this "
        "server's certificate, or the server's own certificate when it is "
        "self-signed. Trusted for this connector only."
    ),
)
# Custom HTTP's request headers are credentials: encrypted, never returned,
# and not kept when the connector moves (M1-193). Older connectors keep
# theirs under the setting of the same name until they are saved here.
CUSTOM_HEADERS = _credential(
    "headers",
    "Request headers",
    kind="textarea",
    required=False,
    helper=(
        "JSON object of HTTP headers sent with every request. Stored "
        "encrypted with the other credentials."
    ),
    placeholder='{"X-Service-Token":"..."}',
    default={},
)
# Kinds whose address can be a server of the customer's own, so whose
# certificate can come from a private authority. Sentry and Splunk are
# intake-only and make no outbound call.
_PRIVATE_CA_KINDS = frozenset(
    kind
    for kind, item in _KINDS.items()
    if item.supports_base_url and kind not in {"sentry", "splunk"}
)

_AUTH_FIELDS: dict[str, dict[str, tuple[IntegrationFieldSpec, ...]]] = {
    "github": {
        "pat": (
            _credential(
                "token",
                "Personal access token",
                doc_url="https://github.com/settings/tokens",
            ),
        ),
        "app": (
            _credential("app_id", "App ID", kind="text"),
            _credential("installation_id", "Installation ID", kind="text"),
            _credential(
                "private_key",
                "Private key",
                kind="textarea",
                placeholder="-----BEGIN PRIVATE KEY-----",
            ),
            _credential(
                "installation_token",
                "Installation token",
                required=False,
                helper="Optional cached installation token. Normally OpsMender mints one from the app credentials.",
            ),
        ),
    },
    "gitlab": {"pat": (TOKEN,), "oauth": (ACCESS_TOKEN,)},
    "gitea": {"pat": (TOKEN,)},
    "bitbucket": {
        "pat": (
            _credential(
                "email",
                "Atlassian account email",
                kind="text",
                required=False,
                helper="Used with Bitbucket Cloud API tokens; omit for Data Center bearer tokens.",
            ),
            API_TOKEN,
        ),
        "oauth": (ACCESS_TOKEN,),
    },
    "azure_devops": {"pat": (TOKEN,), "oauth": (ACCESS_TOKEN,)},
    "jira": {
        "pat": (
            _credential(
                "email",
                "Atlassian account email",
                kind="text",
                required=False,
                helper=(
                    "Required for Jira Cloud: the account the API token belongs "
                    "to. Leave blank only for a Server or Data Center personal "
                    "access token."
                ),
            ),
            API_TOKEN,
            _credential(
                "webhook_secret",
                "Ticket-sync webhook secret",
                required=False,
                helper="Optional HMAC secret for signed inbound Jira ticket-sync webhooks.",
            ),
        ),
        "oauth": (
            ACCESS_TOKEN,
            _credential(
                "webhook_secret",
                "Ticket-sync webhook secret",
                required=False,
                helper="Optional HMAC secret for signed inbound Jira ticket-sync webhooks.",
            ),
        ),
        "basic": (
            USERNAME,
            PASSWORD,
            _credential(
                "webhook_secret",
                "Ticket-sync webhook secret",
                required=False,
                helper="Optional HMAC secret for signed inbound Jira ticket-sync webhooks.",
            ),
        ),
    },
    "confluence": {
        "pat": (
            # A Server or Data Center token is sent alone, as for Jira; the
            # adapter refuses a Cloud site's token without it (M1-198).
            _credential(
                "email",
                "Email",
                kind="text",
                required=False,
                helper=(
                    "Required for Confluence Cloud: the account the API token "
                    "belongs to. Leave blank only for a Server or Data Center "
                    "personal access token."
                ),
            ),
            API_TOKEN,
        ),
        "oauth": (ACCESS_TOKEN,),
        "basic": (USERNAME, PASSWORD),
    },
    "servicenow": {
        "oauth": (
            ACCESS_TOKEN,
            _credential(
                "webhook_token",
                "Ticket-sync webhook token",
                required=False,
                helper="Optional shared token for inbound ServiceNow ticket-sync webhooks.",
            ),
        ),
        "basic": (
            USERNAME,
            PASSWORD,
            _credential(
                "webhook_token",
                "Ticket-sync webhook token",
                required=False,
                helper="Optional shared token for inbound ServiceNow ticket-sync webhooks.",
            ),
        ),
    },
    "linear": {"api_key": (API_KEY,), "oauth": (ACCESS_TOKEN,)},
    "notion": {"api_key": (API_KEY,), "oauth": (ACCESS_TOKEN,)},
    "google_docs": {
        "oauth": (ACCESS_TOKEN,),
        "custom": (
            _credential("client_email", "Service-account email", kind="text"),
            _credential(
                "private_key",
                "Private key",
                kind="textarea",
                placeholder="-----BEGIN PRIVATE KEY-----",
            ),
            _credential(
                "delegated_user",
                "Delegated user",
                kind="text",
                required=False,
                helper="Optional Google Workspace user for domain-wide delegation.",
            ),
            _credential(
                "token_uri",
                "Token URI",
                kind="url",
                required=False,
                placeholder="https://oauth2.googleapis.com/token",
            ),
        ),
    },
    "jenkins": {
        "basic": (USERNAME, PASSWORD),
        "pat": (USERNAME, API_TOKEN),
    },
    "circleci": {"api_key": (API_KEY,)},
    "azure_pipelines": {"pat": (TOKEN,), "oauth": (ACCESS_TOKEN,)},
    "terraform_cloud": {"api_key": (API_KEY,)},
    "argocd": {"pat": (TOKEN,), "oauth": (ACCESS_TOKEN,)},
    "ansible": {"pat": (TOKEN,), "basic": (USERNAME, PASSWORD)},
    "statuspage": {"api_key": (API_KEY,)},
    # These catalog entries currently represent inbound alert providers and do
    # not have outbound adapters yet. Their fields capture what an outbound
    # adapter (or a richer inbound correlation) will need and guide the operator.
    "sentry": {
        "pat": (
            _credential(
                "token",
                "Auth token",
                helper="A Sentry internal-integration or user auth token.",
                doc_url="https://sentry.io/settings/account/api/auth-tokens/",
            ),
        ),
        "oauth": (ACCESS_TOKEN,),
    },
    "newrelic": {
        "api_key": (
            _credential(
                "api_key",
                "User API key",
                helper="A New Relic User key (starts with 'NRAK-').",
                doc_url="https://docs.newrelic.com/docs/apis/intro-apis/new-relic-api-keys/",
            ),
        ),
    },
    "splunk": {
        "pat": (
            _credential(
                "token",
                "Auth token",
                helper="A Splunk authentication (bearer) token for the management API.",
                doc_url="https://docs.splunk.com/Documentation/Splunk/latest/Security/CreateauthtokensonSplunkWeb",
            ),
        ),
        "basic": (USERNAME, PASSWORD),
    },
    "kubernetes": {
        "pat": (
            TOKEN,
            _credential(
                "ca_cert",
                "CA certificate",
                kind="textarea",
                required=False,
                placeholder="-----BEGIN CERTIFICATE-----",
            ),
        ),
        "custom": (
            _credential(
                "headers",
                "Request headers",
                kind="textarea",
                helper="JSON object of HTTP headers sent to the Kubernetes API.",
                placeholder='{"Authorization":"Bearer …"}',
                default={},
            ),
            _credential(
                "ca_cert",
                "CA certificate",
                kind="textarea",
                required=False,
                placeholder="-----BEGIN CERTIFICATE-----",
            ),
        ),
    },
    "zendesk": {
        "basic": (EMAIL, API_TOKEN),
        "oauth": (ACCESS_TOKEN,),
    },
    "freshservice": {"api_key": (API_KEY,)},
    "asana": {"pat": (TOKEN,), "oauth": (ACCESS_TOKEN,)},
    "custom": {
        "none": (CUSTOM_HEADERS,),
        "pat": (TOKEN, CUSTOM_HEADERS),
        "api_key": (
            API_KEY,
            _credential(
                "header",
                "Header name",
                kind="text",
                required=False,
                placeholder="X-API-Key",
            ),
            CUSTOM_HEADERS,
        ),
        "basic": (USERNAME, PASSWORD, CUSTOM_HEADERS),
        # The headers are this sign-in method's credential (M1-193).
        "custom": (dataclasses.replace(CUSTOM_HEADERS, required=True),),
    },
}

# How a kind's adapter reads a required credential when it reads other
# names in its place (M1-213), so an API client that sends one is not
# refused: kind, sign-in method, then the credential the method lists and
# every name the adapter reads for it, the listed one included, in the
# adapter's order. The adapter takes the first that is set, a value of
# only spaces included, so that one must hold a credential. A tuple of
# names is taken only when all are set. The form asks for the listed names
# only. Sentry, New Relic and Splunk have no adapter, so none is declared.
_TOKEN_THEN_ACCESS_TOKEN = ("token", "access_token")
_ACCESS_TOKEN_THEN_TOKEN = ("access_token", "token")
_ACCESS_TOKEN_THEN_API_KEY = ("access_token", "api_key")
_API_KEY_THEN_TOKEN = ("api_key", "token")
_ATLASSIAN_READS = {
    "pat": {"api_token": ("token", "api_token")},
    "basic": {
        "username": ("username", "email"),
        "password": ("password", "api_token"),
    },
}
_JENKINS_SECRET = ("api_token", "token", "password")
_ARGOCD_TOKEN = ("access_token", "token", "api_key")
_ASANA_TOKEN = ("access_token", "token", "pat")
_KUBERNETES_CREDENTIAL = ("token", "access_token", "headers")
_CREDENTIAL_READS: dict[
    str, dict[str, dict[str, tuple[str | tuple[str, ...], ...]]]
] = {
    # A cached installation token is used as it is, before the app's keys.
    "github": {
        "app": {
            name: ("installation_token", name)
            for name in ("app_id", "installation_id", "private_key")
        }
    },
    "gitlab": {
        "pat": {"token": _TOKEN_THEN_ACCESS_TOKEN},
        "oauth": {"access_token": _TOKEN_THEN_ACCESS_TOKEN},
    },
    "gitea": {"pat": {"token": ("token", "api_token")}},
    "bitbucket": {"pat": _ATLASSIAN_READS["pat"]},
    "azure_devops": {
        "pat": {"token": _ACCESS_TOKEN_THEN_TOKEN},
        "oauth": {"access_token": _ACCESS_TOKEN_THEN_TOKEN},
    },
    "jira": _ATLASSIAN_READS,
    "confluence": _ATLASSIAN_READS,
    "linear": {
        "api_key": {"api_key": _ACCESS_TOKEN_THEN_API_KEY},
        "oauth": {"access_token": _ACCESS_TOKEN_THEN_API_KEY},
    },
    "notion": {
        "api_key": {"api_key": _ACCESS_TOKEN_THEN_API_KEY},
        "oauth": {"access_token": _ACCESS_TOKEN_THEN_API_KEY},
    },
    "google_docs": {
        "custom": {"client_email": ("client_email", "service_account_email")}
    },
    "jenkins": {
        "basic": {"password": _JENKINS_SECRET},
        "pat": {"api_token": _JENKINS_SECRET},
    },
    "azure_pipelines": {
        "pat": {"token": _ACCESS_TOKEN_THEN_TOKEN},
        "oauth": {"access_token": _ACCESS_TOKEN_THEN_TOKEN},
    },
    "terraform_cloud": {"api_key": {"api_key": _API_KEY_THEN_TOKEN}},
    "argocd": {
        "pat": {"token": _ARGOCD_TOKEN},
        "oauth": {"access_token": _ARGOCD_TOKEN},
    },
    # A token when one is set, whatever the sign-in method; a username and
    # password otherwise.
    "ansible": {
        "pat": {"token": ("access_token", "token", ("username", "password"))},
        "basic": {
            "username": ("access_token", "token", "username"),
            "password": ("access_token", "token", "password"),
        },
    },
    "statuspage": {"api_key": {"api_key": _API_KEY_THEN_TOKEN}},
    # A token when one is set, whatever the sign-in method, sent in place of
    # the request headers' own Authorization; the headers otherwise. Headers
    # in a token's place must carry a credential, as Test requires.
    "kubernetes": {
        "pat": {"token": _KUBERNETES_CREDENTIAL},
        "custom": {"headers": _KUBERNETES_CREDENTIAL},
    },
    "zendesk": {"basic": {"api_token": ("token", "api_token")}},
    "freshservice": {"api_key": {"api_key": _API_KEY_THEN_TOKEN}},
    "asana": {
        "pat": {"token": _ASANA_TOKEN},
        "oauth": {"access_token": _ASANA_TOKEN},
    },
    "custom": {
        "pat": {"token": _TOKEN_THEN_ACCESS_TOKEN},
        "api_key": {"api_key": _API_KEY_THEN_TOKEN},
    },
}
# Names an adapter also sends that do not stand for a listed credential:
# Custom HTTP sends its request headers under every sign-in method, but a
# method's own credential is what that method adds, and headers alone
# belong to the Custom headers method (M1-213).
_DECLINED_READS: dict[tuple[str, str, str], tuple[str, ...]] = {
    ("custom", "pat", "token"): ("headers",),
    ("custom", "api_key", "api_key"): ("headers",),
    ("custom", "basic", "username"): ("headers",),
    ("custom", "basic", "password"): ("headers",),
}


def _updatable_fields() -> IntegrationFieldSpec:
    """Fields an admin lets the AI change besides the kind's own list
    (M1-152): an instance's mandatory custom fields, say."""
    return _config(
        "updatable_fields",
        "Additional updatable fields",
        helper=(
            "Comma-separated field names the AI may also set when it updates "
            "a record, besides the standard ones."
        ),
        placeholder="u_business_impact,custom_fields",
    )


_AZURE_ORGANIZATION_HELPER = (
    "Required for Azure DevOps Services. Leave blank when the base URL is "
    "a self-hosted collection."
)

# The REST API version Azure DevOps is asked for (CI-14, M1-193). Microsoft's
# REST API versioning page: Server 2022 serves up to 7.0, Server 2020 up to
# 6.0, Server 2019 up to 5.0; Services serves the current 7.1.
AZURE_API_VERSION = "7.1"


def _azure_api_version() -> IntegrationFieldSpec:
    return _config(
        "api_version",
        "API version",
        placeholder=AZURE_API_VERSION,
        helper=(
            "The REST API version OpsMender asks for. Leave blank for "
            f"{AZURE_API_VERSION} (Azure DevOps Services). Azure DevOps Server "
            "2022 needs 7.0, Server 2020 6.0, Server 2019 5.0."
        ),
    )


# Where the Ansible controller API lives (IA-13, M1-193): /api/v2/ on AWX
# and Automation Controller 2.4, /api/controller/v2/ behind the Ansible
# Automation Platform 2.5 gateway.
ANSIBLE_API_PREFIX = "/api/v2/"

_CONFIG_FIELDS: dict[str, tuple[IntegrationFieldSpec, ...]] = {
    "github": (
        _config("owner", "Default owner", placeholder="acme"),
        _config("repo", "Default repository", placeholder="service"),
        _config(
            "api_version",
            "API version",
            placeholder="2022-11-28",
            default="2022-11-28",
        ),
    ),
    "gitlab": (_config("project", "Default project", placeholder="group/project"),),
    "gitea": (
        _config("owner", "Default owner", placeholder="acme"),
        _config("repo", "Default repository", placeholder="service"),
    ),
    "bitbucket": (
        _config(
            "edition",
            "Edition",
            kind="select",
            options=(("cloud", "Cloud"), ("data_center", "Data Center")),
            default="cloud",
        ),
        _config("workspace", "Cloud workspace", placeholder="acme"),
        _config("project", "Data Center project", placeholder="OPS"),
        _config("repo", "Default repository", placeholder="service"),
    ),
    "azure_devops": (
        _config(
            "organization",
            "Organization",
            placeholder="acme",
            helper=_AZURE_ORGANIZATION_HELPER,
        ),
        _config("project", "Default project", placeholder="Operations"),
        _config("repository", "Default repository", placeholder="service"),
        _azure_api_version(),
        _updatable_fields(),
    ),
    "jira": (
        _config(
            "edition",
            "Edition",
            kind="select",
            options=(
                ("cloud", "Cloud"),
                ("server", "Server / Data Center"),
            ),
            default="cloud",
        ),
        _config("api_version", "API version", placeholder="3"),
        _config("project_key", "Default project key", placeholder="OPS"),
        _config("issue_type", "Default issue type", placeholder="Task"),
        _config(
            "ticket_sync_enabled",
            "Ticket sync",
            kind="select",
            options=(("false", "Disabled"), ("true", "Enabled")),
            default=False,
        ),
        _config(
            "status_map",
            "Ticket status map",
            kind="textarea",
            helper="JSON object mapping OpsMender statuses to Jira statuses.",
            placeholder='{"open":"To Do","in_progress":"In Progress","resolved":"Done"}',
            default={},
        ),
    ),
    "confluence": (
        _config(
            "edition",
            "Edition",
            kind="select",
            options=(("cloud", "Cloud"), ("on_prem", "On-premises")),
            default="cloud",
        ),
        _config(
            "space_id",
            "Default space ID",
            placeholder="98765",
            helper=(
                "Cloud: the numeric space id, for example 98765. "
                "On-premises: the space key, for example OPS."
            ),
        ),
    ),
    "servicenow": (
        _config("table", "Default table", placeholder="incident", default="incident"),
        _config(
            "allowed_tables",
            "Allowed tables",
            helper=(
                "Comma-separated tables the AI may read and change besides the "
                "default table. Leave blank to allow only the default table."
            ),
            placeholder="problem,change_request",
        ),
        _config(
            "ticket_sync_enabled",
            "Ticket sync",
            kind="select",
            options=(("false", "Disabled"), ("true", "Enabled")),
            default=False,
        ),
        _config(
            "status_map",
            "Ticket status map",
            kind="textarea",
            helper="JSON object mapping OpsMender statuses to ServiceNow states.",
            placeholder='{"open":"1","in_progress":"2","resolved":"6"}',
            default={},
        ),
        _updatable_fields(),
    ),
    "linear": (_config("team_id", "Default team ID"), _updatable_fields()),
    "notion": (
        _config("parent_page_id", "Default parent page ID"),
        _config("data_source_id", "Default data source ID"),
        _config(
            "notion_version",
            "Notion API version",
            placeholder="2026-03-11",
            default="2026-03-11",
        ),
    ),
    "google_docs": (),
    "jenkins": (_config("job", "Default job", placeholder="folder/service"),),
    "circleci": (
        _config("project_slug", "Default project slug", placeholder="gh/acme/service"),
    ),
    "azure_pipelines": (
        _config(
            "organization",
            "Organization",
            placeholder="acme",
            helper=_AZURE_ORGANIZATION_HELPER,
        ),
        _config("project", "Default project", placeholder="Operations"),
        _azure_api_version(),
    ),
    "terraform_cloud": (
        _config("organization", "Organization", required=True, placeholder="acme"),
        _config("workspace_id", "Default workspace ID", placeholder="ws-…"),
    ),
    "argocd": (
        _config("application", "Default application", placeholder="production-service"),
    ),
    "ansible": (
        _config(
            "api_prefix",
            "API prefix",
            placeholder="/api/controller/v2/",
            helper=(
                f"The path of the controller API. Leave blank for "
                f"{ANSIBLE_API_PREFIX} (AWX, Automation Controller 2.4). Behind "
                "the Ansible Automation Platform 2.5 gateway, enter "
                "/api/controller/v2/ with the gateway's address as the base URL."
            ),
        ),
    ),
    "statuspage": (_config("page_id", "Page ID", required=True),),
    "sentry": (
        _config(
            "organization",
            "Organization slug",
            required=True,
            placeholder="acme",
            helper="Your Sentry organization slug (the /organizations/<slug>/ path segment).",
        ),
        _config(
            "project",
            "Project slug",
            placeholder="backend",
            helper="Optional default project slug for project-scoped queries.",
        ),
        _config(
            "environment",
            "Environment",
            placeholder="production",
            helper="Optional environment filter (e.g. production, staging).",
        ),
    ),
    "newrelic": (
        _config(
            "account_id",
            "Account ID",
            required=True,
            placeholder="1234567",
            helper="Your New Relic account ID. NerdGraph queries are account-scoped.",
        ),
        _config(
            "region",
            "Region",
            kind="select",
            options=(
                ("us", "US (api.newrelic.com)"),
                ("eu", "EU (api.eu.newrelic.com)"),
            ),
            default="us",
            helper="The data-center region your New Relic account lives in.",
        ),
    ),
    "splunk": (
        _config(
            "index",
            "Default index",
            placeholder="main",
            helper="Optional default index to search.",
        ),
        _config(
            "app",
            "App context",
            placeholder="search",
            helper="Optional Splunk app namespace for searches.",
        ),
    ),
    "kubernetes": (
        _config(
            "namespace", "Default namespace", placeholder="default", default="default"
        ),
        _config(
            "verify_tls",
            "Verify TLS",
            kind="select",
            options=(("true", "Yes"), ("false", "No")),
            default=True,
        ),
        _config(
            "replacing_owner_kinds",
            "Owners that replace their pods",
            helper=(
                "Comma-separated owner kinds, besides Kubernetes' own "
                "ReplicaSet, StatefulSet, DaemonSet and ReplicationController, "
                "whose pods the AI may delete because the owner creates a new "
                "one. Write Kind for that kind in any API group, or group/Kind "
                "for one group only."
            ),
            placeholder="postgresql.cnpg.io/Cluster,StrimziPodSet",
        ),
    ),
    "zendesk": (_updatable_fields(),),
    "freshservice": (_updatable_fields(),),
    "asana": (_config("project_id", "Default project ID"), _updatable_fields()),
    "custom": (
        _config("health_path", "Health path", placeholder="/ready"),
        # What Test needs from the health path's answer (M1-193).
        _config(
            "expected_status",
            "Expected status",
            kind="number",
            placeholder="200",
            helper=(
                "Optional: the status, from 200 to 299, Test needs from the "
                "health path. Leave blank to accept any 2xx answer."
            ),
        ),
        _config(
            "expected_text",
            "Expected text",
            placeholder='"status":"ok"',
            helper="Optional: text the health path's answer must contain.",
        ),
        _config(
            "expected_json_key",
            "Expected JSON key",
            placeholder="status",
            helper=(
                "Optional: a key the health path's answer must have, as a "
                "JSON object. Without an expected text or key, Test checks "
                "only the status."
            ),
        ),
    ),
}


def register_adapter(adapter: IntegrationAdapter) -> IntegrationAdapter:
    if adapter.kind not in _KINDS:
        raise ValueError(f"Unknown integration kind: {adapter.kind}")
    _ADAPTERS[adapter.kind] = adapter
    return adapter


def get_adapter(kind: str) -> IntegrationAdapter | None:
    return _ADAPTERS.get(kind)


def get_kind(kind: str) -> IntegrationKind | None:
    return _KINDS.get(kind)


def list_kinds() -> list[IntegrationKind]:
    return sorted(_KINDS.values(), key=lambda item: item.label)


def field_schema(
    kind: str,
    auth_type: str,
) -> tuple[tuple[IntegrationFieldSpec, ...], tuple[IntegrationFieldSpec, ...]]:
    """Return credential/config fields for one catalog kind and auth shape."""

    definition = get_kind(kind)
    if definition is None:
        raise KeyError(kind)
    if auth_type not in definition.auth_types:
        raise ValueError(f"Unsupported auth type '{auth_type}' for {kind}")
    credentials = _AUTH_FIELDS.get(kind, {}).get(auth_type, ())
    if kind in _PRIVATE_CA_KINDS and all(
        field.name != CA_CERT.name for field in credentials
    ):
        credentials = (*credentials, CA_CERT)
    return credentials, _CONFIG_FIELDS.get(kind, ())


def credential_fields_by_auth(
    kind: str,
) -> dict[str, tuple[IntegrationFieldSpec, ...]]:
    definition = get_kind(kind)
    if definition is None:
        raise KeyError(kind)
    return {
        auth_type: field_schema(kind, auth_type)[0]
        for auth_type in definition.auth_types
    }


def config_fields(kind: str) -> tuple[IntegrationFieldSpec, ...]:
    definition = get_kind(kind)
    if definition is None:
        raise KeyError(kind)
    return _CONFIG_FIELDS.get(kind, ())


def base_url_metadata(kind: str) -> tuple[str | None, str | None]:
    definition = get_kind(kind)
    if definition is None:
        raise KeyError(kind)
    return _BASE_URL_METADATA.get(kind, (None, None))


_TRUE = frozenset({"true", "1", "yes", "on"})
_FALSE = frozenset({"false", "0", "no", "off"})


def config_flag(config: dict[str, Any] | None, name: str, default: bool) -> bool:
    """A yes-or-no setting, read the same way it is saved.

    The text "false" is false. A row saved before settings were checked
    can hold the text instead of the boolean (M1-157).
    """
    value = (config or {}).get(name)
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower() if value is not None else ""
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


# Values an adapter reads although the form does not offer them: every
# Atlassian adapter treats any edition but "cloud" as a server edition.
_ATLASSIAN_EDITIONS = frozenset({"cloud", "server", "data_center", "on_prem"})
_OPTION_ALIASES = {
    ("jira", "edition"): _ATLASSIAN_EDITIONS,
    ("confluence", "edition"): _ATLASSIAN_EDITIONS,
    ("bitbucket", "edition"): _ATLASSIAN_EDITIONS,
}


def _coerce(
    field: IntegrationFieldSpec, value: Any, aliases: frozenset[str] = frozenset()
) -> Any:
    if isinstance(field.default, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        text = value.strip().lower() if isinstance(value, str) else ""
        if text in _TRUE or text in _FALSE:
            return text in _TRUE
        raise ValueError(f"{field.label} must be true or false.")
    if isinstance(field.default, dict):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        if not isinstance(value, dict):
            raise ValueError(f"{field.label} must be a JSON object.")
        return value
    if field.kind == "number":
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = math.nan
        if isinstance(value, bool) or not math.isfinite(number):
            raise ValueError(f"{field.label} must be a number.")
        return int(number) if number.is_integer() else number
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        raise ValueError(f"{field.label} must be text.")
    options = {option for option, _ in field.options}
    if options and value not in options and value not in aliases:
        allowed = ", ".join(sorted(options))
        raise ValueError(f"{field.label} must be one of: {allowed}.")
    return value


_API_VERSION = re.compile(r"[0-9]{1,2}\.[0-9]{1,2}(-preview(\.[0-9]{1,3})?)?")
_API_PREFIX = re.compile(r"/([A-Za-z0-9_-]+/)+")


def _api_version(value: str) -> str:
    text = value.strip()
    if not _API_VERSION.fullmatch(text):
        raise ValueError(
            "API version must be a version such as 7.1, 7.0 or 7.1-preview.1."
        )
    return text


def _api_prefix(value: str) -> str:
    text = value.strip()
    text = ("" if text.startswith("/") else "/") + text
    text += "" if text.endswith("/") else "/"
    if not _API_PREFIX.fullmatch(text):
        raise ValueError(
            "API prefix must be a path of letters, digits, hyphens and "
            "underscores, such as /api/controller/v2/, with no address, "
            "query or traversal."
        )
    return text


def _success_status(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and 200 <= value <= 299:
        return value
    raise ValueError("Expected status must be a whole number from 200 to 299.")


# Settings with a fixed form, checked on save and again before each call.
_FORMATS = {
    ("azure_devops", "api_version"): _api_version,
    ("azure_pipelines", "api_version"): _api_version,
    ("ansible", "api_prefix"): _api_prefix,
    ("custom", "expected_status"): _success_status,
}


def checked_setting(connector: Any, name: str, default: str) -> str:
    """A setting with a fixed form, or its default when it is blank; a
    ValueError when a stored value does not fit (M1-193)."""
    value = str((connector.config or {}).get(name) or "").strip()
    return _FORMATS[(connector.kind, name)](value) if value else default


def coerce_config(
    kind: str, config: dict[str, Any], stored: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A connector's settings checked and converted against its kind's
    fields, or a ValueError naming the first that does not fit.

    A key the kind does not define is kept as it is: the connector form
    stores extra variables that way. An empty value leaves the setting out.
    A value equal to the ``stored`` one is kept as it is, so a row saved
    before settings were checked can still be renamed or disabled.
    """
    fields = {field.name: field for field in config_fields(kind)}
    stored = stored or {}
    result: dict[str, Any] = {}
    for name, value in config.items():
        field = fields.get(name)
        if field is None or (name in stored and stored[name] == value):
            result[name] = value
        elif value is not None and value != "":
            aliases = _OPTION_ALIASES.get((kind, name), frozenset())
            result[name] = _coerce(field, value, aliases)
            if (kind, name) in _FORMATS:
                result[name] = _FORMATS[(kind, name)](result[name])
    return result


def missing_required_settings(kind: str, config: dict[str, Any]) -> list[str]:
    """The labels of the kind's required settings that ``config`` leaves
    empty (M1-193)."""
    return [
        field.label
        for field in config_fields(kind)
        if field.required and not str(config.get(field.name) or "").strip()
    ]


def missing_required_credentials(
    kind: str, auth_type: str, auth: dict[str, Any] | None
) -> list[str]:
    """The labels of the credentials the kind's sign-in method requires
    that ``auth`` leaves empty (M1-198). An empty object counts as empty.
    A credential is judged as its adapter reads it, other names included
    (M1-213); the label is the listed one."""
    auth = auth or {}
    reads = _CREDENTIAL_READS.get(kind, {}).get(auth_type, {})
    return [
        field.label
        for field in field_schema(kind, auth_type)[0]
        if field.required
        and not _readable(field.name, reads.get(field.name, (field.name,)), auth)
    ]


def _readable(
    listed: str, reads: tuple[str | tuple[str, ...], ...], auth: dict[str, Any]
) -> bool:
    """Whether the adapter finds a credential for ``listed``: it takes the
    first of ``reads`` that is set, so that one must hold a credential."""
    for option in reads:
        if isinstance(option, tuple):
            # Read only when nothing before it is set; each must hold one.
            return all(str(auth.get(name) or "").strip() for name in option)
        value = auth.get(option)
        if not value:
            continue
        if option == "headers" and option != listed:
            # Imported here: the Kubernetes adapter registers itself here.
            from backend.integrations.kubernetes import _carries_a_credential

            return isinstance(value, dict) and _carries_a_credential(
                {str(name): str(item) for name, item in value.items()}
            )
        return bool(str(value).strip())
    return False


def credential_read_order(kind: str, auth_type: str, name: str) -> tuple[str, ...]:
    """The names the required-credential check takes alone for the
    credential ``name``, in the adapter's order, the listed one included,
    read from the table the check uses so the kinds API and the check
    agree (M1-227). Empty when only the listed name counts. A set of names
    taken only together ends the list, as it ends the check: no one name
    stands for it."""
    names: list[str] = []
    for option in _CREDENTIAL_READS.get(kind, {}).get(auth_type, {}).get(name, ()):
        if isinstance(option, tuple):
            break
        names.append(option)
    return tuple(names) if len(names) > 1 else ()
