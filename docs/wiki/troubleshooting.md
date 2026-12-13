# Troubleshooting Guide

This guide covers common issues you might encounter while deploying, configuring, or operating the OpsMender AI (OpsMender).

## Start with the doctor

`opsmender doctor` checks the configuration, the production startup guard, the database and its schema, the MCP servers (an active one whose stored values cannot be read is named as failed, not probed), tool sources, the saved connector addresses (an enabled connector whose address the connector rules refuse is named with the reason, and a SOCKS outbound proxy, which connector calls do not support, is a warning), the stored credentials (every row holding a stored secret this server's secret key cannot decrypt is named, never its value: connectors, chat channels, SSO, MFA, MCP servers and their OAuth tokens, email and voice settings; values that open only with the key in force before `OPSMENDER_SECRET_KEY` was read from the env file, and MCP server values still stored as entered, are counted in separate warnings; see section 8), the default model (a workspace with more than one model config marked default is named, with its configs and the one the server uses: the earliest created of the enabled ones, or of all of them when none is enabled; choosing a default clears the others, with the Default button on the Models page, which shows only on a config not marked default, or with `POST /models/configs/{id}/set-default` for any config), paging chains and Slack Socket Mode, and then reads the server's own log file and lists its warnings and errors of the last 24 hours. A failed check makes it exit with 1; warnings do not. Run it where the server runs, so it reads the same settings: its first line, **Configuration**, names the env file it read.

| How OpsMender runs | Command |
|---|---|
| Standalone binary | `./opsmender doctor` |
| From source | `uv run opsmender doctor` |
| Docker Compose | `docker compose -f docker/docker-compose.yml exec app python -m cli.opsmender doctor` |
| Docker Compose, container restarting | `docker compose -f docker/docker-compose.yml run --rm --no-deps app python -m cli.opsmender doctor` |
| Distributed Compose | `docker compose -f docker/docker-compose.distributed.yml exec api python -m cli.opsmender doctor`, or `worker`, `scheduler` or `dispatcher` in place of `api` |
| Helm | `kubectl exec deploy/<release>-opsmender -- python -m cli.opsmender doctor` (the Deployment is named after the release alone when the release name contains `opsmender`) |

When the database does not answer, the checks that read it are skipped in one line, and the **Database** line names the database (driver, host, port and name, never the user or any part of the password, even one with an `@` in it) and the error's type. A database URL that cannot be read at all is named only by its error's type, here and in the server's startup traceback. A configuration that cannot be loaded, such as a value that is not a number, is reported as the failed **Configuration** check, and the log is still shown: the doctor finds it through the env file the loader read (`.env`, or the one `--config` names) and the process environment.

**Where the log is.** Every server process keeps a copy of its log in `opsmender.log`, in the directory of `OPSMENDER_AUDIT_LOG` (`./logs` by default, `/app/logs` in the container, which Compose mounts from `logs/` and Helm from its persistent volume). In a distributed deployment each role writes its own, `opsmender-api.log`, `opsmender-worker.log` and so on, and the doctor reads every `opsmender*.log` in that directory, so the doctor in any role's container shows the other roles' errors too. The file holds the server's log records at the level the Config page sets, without the HTTP access lines. It is rotated at 5 MiB with two older copies kept (`.1`, `.2`), so each process keeps at most 15 MiB. The server creates the file, and the directory when it is missing, readable by their owner only, so on a Docker host `logs/opsmender.log` belongs to root: read it through the doctor, or with `sudo`. `OPSMENDER_LOG_FILE` moves it (the doctor then reads that one file and its copies) and `off` keeps the log on the console only. A server that cannot open or write the file says so once on the console and carries on with the console only until it restarts; a record that cannot be formatted is reported the way Python's logging reports it, and the file carries on. With Helm and `persistence.enabled: false` there is no `/app/logs` and the server, running as uid 10001, cannot create it, so the log stays on the pod's console; set `OPSMENDER_LOG_FILE` to a writable path such as `/tmp/opsmender.log` (lost when the pod restarts) or keep persistence on. Give each process its own file: several processes writing one file (uvicorn `--workers`, or Helm replicas sharing one volume) is not supported.

**What the doctor reads.** The warnings and errors of the last 24 hours in each file and its rotated copies, newest last, with a repeated message shown once with its count. A file too large to read whole (one another program writes, for example) is read from its end, and the doctor then says from when the records it read begin instead of claiming 24 hours. A record stamped more than five minutes ahead of the doctor's clock is not counted. `opsmender doctor --logs 100` also prints the last 100 lines of each log file, at every level and with full tracebacks; N must be at least 1.

**What is masked.** Before a record is written to the file (its message and traceback; its time, level and logger name are kept), and again before the doctor prints a line (past a check's name):
- A URL's user and password are removed, up to the last `@` on its line, and the URL is cut to its scheme and host (no path or query).
- Intake tokens in paths are cut to their first eight characters, and `token` and `access_token` query values are blanked.
- A quoted JSON field with a secret's name is replaced, with the same field masker that tool output goes through, and so are strings shaped like keys and tokens: private key blocks, JWTs, bearer tokens (any length when they hold a digit), basic credentials, the key formats of common providers, and Slack app-level (`xapp-`) tokens.
- An unquoted `Authorization`, `Proxy-Authorization`, `Cookie` or `Set-Cookie` value is replaced to the end of its line (a quoted one, within its quotes).
- Any value after a name that ends in `password`, `passwd`, `pwd`, `secret`, `token`, an API, access, private or secret key, `authorization` or `cookie`, followed by `=` or `:`, is replaced at any length, quoted or not: `client_secret=...`, `PGPASSWORD=...`, `OPSMENDER_JWT_SECRET=...`, `jwt_secret='...'`, `'X-Vault-Token': '...'`. A name with no value after it, such as "token bucket", is kept. A quoted value runs to the next quote on its line; when that quote opened the next field's value (`DB_PASSWORD="a b API_TOKEN="..."`), the value after it is replaced too.
- Then, as in tool output, a value of 8 or more characters: after `DB_PASS` (in capitals), `SECRET_KEY_BASE`, `FERNET_KEY`, `ENCRYPTION_KEY` or a secret's name with a number (`DB_PASSWORD2`); after a flag (`--password value`, `--client-secret value`, not help text such as `--token string`); after a quoted name (`{'FERNET_KEY': '...'}`); alone on the next line under a secret's name; and in a YAML environment entry (`- name: DB_PASSWORD`, then `value: ...`). After the newer names a value that is plainly a reference or a resource name (`${...}`, `arn:...`, `projects/...`) is kept.
- The `[parameters: ...]` line of a database error is replaced.

Control characters other than tab and line break are written as escapes, and every line of a record after its first is indented by two spaces, so no line of a logged message can pass for a record of its own. This is pattern matching, so it is best-effort: a webhook URL written without its scheme, query values under other names in a bare path (`auth=`, `key=`, `code=`), the second line of a `[parameters: ...]` block that spans lines, the lines of a YAML block scalar (`password: |`) and a Ruby hash's value (`"password"=>"..."`), whose `|` or `>` the rule above replaces first, and values no pattern recognises are kept. The console output keeps the full records. The doctor prints ASCII only and shows control characters as escapes, so log text cannot change the terminal.

**What is not in the file.** An error while the configuration loads happens before the server can open the file; the doctor reports it itself. The container's migration step (`alembic upgrade head`) runs before the server starts, so its error stays in the container output (`docker compose -f docker/docker-compose.yml logs app`); the doctor's **Database schema** line says whether the schema is at this build's newest migration.

**Known limits.**
- The server makes a new file owner-only, but a file that already exists keeps its mode, and a symbolic link at the file's path is followed.
- On Windows, a rotation that falls at the moment the doctor reads the file can fail, and the server then writes no more to the file until it restarts.
- At the DEBUG level libraries log values no pattern recognises; the SQLite driver, for one, logs every statement with its parameters.
- A long outage can rotate its own earliest errors out: a stopped database logged about 280 KB in 90 seconds in one test, so the 15 MiB a process keeps hold roughly the last 80 minutes of such an outage.

## 1. Login Issues

**Symptom:** Unable to log in with the default credentials, or getting a 401 Unauthorized error immediately after deployment.
**Resolution:**
- Verify that the backend database has been properly initialized. OpsMender uses Alembic for database migrations. Ensure the migration scripts have run successfully.
- If sign-in goes through OIDC or SAML, check the provider under **Settings -> Workspace** (see the [Advanced Auth Guide](advanced-auth-guide.md)). The login page shows a provider button only when a provider is configured and active. OpsMender does not read identity headers from a reverse proxy.

## 2. Provider Key Errors

**Symptom:** The AI session fails to start, or the chat immediately responds with an "Authentication Error" or "Invalid API Key."
**Resolution:**
- Open **Models** (`/dashboard/models`).
- Ensure the API key for your selected provider is entered correctly.
- Verify that your API key has the necessary permissions and sufficient billing credits.
- If using AWS or GCP, ensure the environment where the OpsMender backend is running has the correct IAM roles or Service Account JSON configured.

## 3. MCP Connectivity Issues

**Symptom:** The AI attempts to use a tool, but the chat shows an error like "Failed to connect to MCP server" or "Tool execution timed out."
**Resolution:**
- **For Stdio (Command-line) Servers:** Verify that the command saved on the **MCP Servers** page is available in the OpsMender backend's system `PATH` (e.g., `python`, `npx`). Ensure any necessary dependencies are installed in that environment.
- **For SSE and HTTP Servers:** Ensure the OpsMender backend container can resolve the hostname of the MCP server. Check for network policies or firewalls blocking traffic between the OpsMender backend and the server's endpoint.
- **Logs:** Run the doctor (see [Start with the doctor](#start-with-the-doctor)). It probes each MCP server and lists the server log's recent warnings and errors; `--logs 100` prints the log's last lines with full tracebacks.

## 4. Approval Stalls

**Symptom:** An AI session seems stuck "Thinking..." for a long period, but no approval prompt appears in the chat.
**Resolution:**
- The AI might be waiting for an approval that failed to render in the UI due to a WebSocket disconnection. Refresh the page.
- Navigate to the **Approvals** tab in the main dashboard. If there is a pending approval there, action it.
- Check the **Audit Log** to see if the tool execution was silently blocked by a Tier 0 timeout or a system-level safety constraint.

## 5. WebSocket / Live-Update Issues

**Symptom:** The Session Chat does not update automatically when the AI responds. You have to manually refresh the page to see new messages.
**Resolution:**
- OpsMender uses WebSockets for real-time chat updates. Ensure your reverse proxy (e.g., Nginx, Traefik) or Load Balancer is configured to support WebSocket upgrades.
- The dashboard sends the signed-in person's token in the handshake's `Sec-WebSocket-Protocol` header, not in the URL, so the proxy must pass that header through to OpsMender and back. A proxy that strips it makes every stream close with code 1008 (policy violation) right after it opens.
- Check the browser's developer console for `WebSocket connection failed` errors.
- If running locally via Docker Compose, ensure port mapping is correct and no local firewall is blocking the WS protocol.

## 6. A Session Ran No Tool Although the Model Proposed Some

**Symptom:** The session's Co-pilot panel says "The model's plan could not be read, so no action was taken." and the Event Stream shows no tool call.
**Resolution:**
- The plan step asks the model for a JSON array of actions, each with a `tool_name`. OpsMender reads the plan only when the answer is nothing but the plan: the array, or one such action on its own, bare or as one Markdown code fence that is the whole answer. Reasoning a model server writes into the answer, opening it with `<think>` and ending at the first `</think>`, is ignored. Any other answer runs nothing, because prose around a plan can quote, offer or withdraw an action, and the summary says the plan could not be read.
- Small local models drift from the format more often. Try a larger model. Or open **Models**, click **Edit** on the model config the session uses and raise **Max Tokens**. An answer cut off at that limit holds no complete plan.

## 7. A Connector Says It Rejected or Could Not Prove the Credential

**Symptom:** A connector's **Test**, or one of its actions in a session, fails with "... rejected the credential (...)" or "... rejected the token (...)", naming the provider, or Argo CD's **Test** says it "did not sign the token in".
**Resolution:**
- **Azure DevOps and Azure Pipelines:** "HTTP 203: it answered with its sign-in page" means Azure DevOps did not accept the token: it has expired, was revoked, or belongs to another organization. Every request asks Azure DevOps for a 401 instead of its sign-in page, and a sign-in page that still comes back fails the action, so a session never reads it as a file. Create a new token and save it in the connector.
- **Azure DevOps and Azure Pipelines, HTTP 401 on a token that was working:** every request asks Azure DevOps for a 401 instead of its sign-in page, and Microsoft's release note for that request header says callers that send it must meet the organization's Microsoft Entra sign-in policies, or may get 401. If a token that was working starts being rejected with HTTP 401, have the token's owner sign in to Azure DevOps again before creating a new token. Whether this applies to personal access tokens is not confirmed.
- **Argo CD:** "rejected the token (Argo CD HTTP 401: ...)" gives Argo CD's own reason, such as an expired token or an invalid session: create a new token for the account and save it. "did not sign the token in" means Argo CD answered without signing the token in, as it does when anonymous access is on (it then serves a wrong token as the anonymous user) or when authentication is turned off on the server, so **Test** could not prove the token. Create a new token and save it; on a server with authentication turned off, **Test** cannot prove a token.
- **Kubernetes with custom authentication:** "Kubernetes needs a credential" means none of the request headers can carry one. Add an `Authorization` header, or the header the proxy in front of the API server checks.

## 8. Stored Secrets Cannot Be Read After a Key Change

**Symptom:** The doctor's **Stored credentials** check names rows that "cannot be read with this server's secret key", a connector shows "Stored credentials cannot be read: enter them again", or a chat channel says its stored values cannot be read. MFA sign-in answers "Your authenticator secret cannot be read with this server's secret key" (HTTP 503) to every authenticator code, and the server log says the user's MFA secret cannot be opened with the secret key in force.
**Resolution:**
- The key that encrypts stored secrets comes from `OPSMENDER_SECRET_KEY`, or from `OPSMENDER_JWT_SECRET` when it is not set, so changing the JWT secret without a dedicated key changes it too. If you still have the old key's text, put it in a variable and run `opsmender rotate-secrets --old-key-env NAME`, first with `--dry-run`: it re-encrypts every stored secret with the current key in one transaction. The steps, and what to do with a running app, are in [Rotating the secret key](advanced-auth-guide.md#rotating-the-secret-key).
- A value neither key opens fails the run with nothing changed and names its table, row and column. Without the old key, enter those credentials again and re-enroll MFA, or put the old key back. A user whose MFA secret cannot be read signs in with a recovery code, which the key does not protect, turns MFA off with another recovery code under **Profile & Settings → Multi-factor authentication**, and sets it up again. That takes two unused recovery codes: with only one left, the user can sign in but cannot turn MFA off or set it up again until the old key is put back or the secrets are rotated to the key in force, and with none left cannot sign in until then. An admin can instead reset their MFA from **People** (**Reset MFA**): their password alone then signs them in and they set MFA up again ([Resetting a user's MFA](auth-guide.md#resetting-a-users-mfa)).
- Both variables are read from the process environment, which wins, then from the env file (`.env`, or the file `--config` names); `--config` applies to every command. Run the doctor and the rotation with the server's env file.
- The check warns "Stored as entered, not encrypted" with a count of MCP server values: tokens and environment values saved by an earlier release, before they were encrypted. They work as they are, and the server encrypts them with its key when it starts. Only the single process or the `api` role does this. If the warning stays after a start, the server's log says why (for example the database refused the write), or a process of the earlier release saved the server again ([MCP server tokens and environment values](advanced-auth-guide.md#mcp-server-tokens-and-environment-values)). `opsmender rotate-secrets` encrypts them too, but only during a real key rotation: it refuses when the old key is the current one. An MCP server whose values the key cannot open is named among the rows that cannot be read; it is left out of AI sessions, its **Test** says so, the MCP Servers page marks it, and, while it is active, `opsmender check` and the doctor's MCP probe name it as failed: put back the key that saved them, or enter its token and environment values again (a save that sends no token, or no environment values, over ones that cannot be read is refused for it, from the page too; **Remove the stored token** and **Remove the stored environment values** in its edit dialog, or the API's `clear_token` and `clear_env_vars`, remove them).
- The check warns that stored secrets "open only with the key in force before OPSMENDER_SECRET_KEY was read from the env file": the install had `OPSMENDER_SECRET_KEY` only in its env file before an upgrade, when it was ignored outside Docker. The server still reads those values. Before changing `OPSMENDER_JWT_SECRET`, run `opsmender rotate-secrets --old-key-env OPSMENDER_JWT_SECRET` with the same configuration to move them to `OPSMENDER_SECRET_KEY`, or, where no JWT secret was set, the same command with the built-in development secret in the variable it names ([Upgrading with OPSMENDER_SECRET_KEY only in the env file](advanced-auth-guide.md#upgrading-with-opsmender_secret_key-only-in-the-env-file)).
- SSO, email and voice while their stored secret cannot be read: SSO sign-in answers "Single sign-on is not available. Contact an administrator." (HTTP 503) and signs nobody in. The email and voice settings pages still load, and their **Test** says "The stored SMTP password cannot be read with this server's secret key" (or "voice auth token"). Before any **Test** or save, the Settings page says so: **Email / SMTP**, **Calling and SMS Settings** and the OIDC part of **Single sign-on (SSO)** show a notice with the way out, and the password or token field, or the client secret's label, says it cannot be read and must be entered again (the settings API's `password_unreadable`, `auth_token_unreadable` and `client_secret_unreadable`, read by admins only, never with a value; they stay true with calling or SSO turned off). A password reset or an invite still gives its link and says why no email was sent, a scheduled report records the same cause as its last error, and a page or notification by SMS or voice call is recorded as a failed delivery with that cause. The server log names the stored secret, its workspace, `opsmender doctor` and `opsmender rotate-secrets --old-key-env NAME`. Run the rotation, or enter the OIDC client secret, the SMTP password or the voice auth token again: saving those settings without entering the secret again is refused (HTTP 400) and changes nothing until it can be read. Turning SSO or calling off needs no secret and keeps the stored one; with calling off, SMS and voice pages use the `OPSMENDER_TWILIO_*` variables when they are set.
