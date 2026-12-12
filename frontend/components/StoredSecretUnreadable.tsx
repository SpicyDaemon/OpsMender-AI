import type { ReactNode } from "react";

/** The way out when stored values cannot be read with this server's secret
 * key, shared by the MCP server dialog (M1-211) and the settings pages. */
export function SecretKeyRemedy() {
  return (
    <p>
      Putting back the secret key that saved the stored values makes them
      readable again, and{" "}
      <code>opsmender rotate-secrets --old-key-env NAME</code> moves them to
      the key in force; <code>opsmender doctor</code> lists every stored value
      the key cannot open.
    </p>
  );
}

/** A settings page's notice, in its error alert style, that its saved
 * secret cannot be read with this server's secret key (M1-219): what fails
 * (the children), then the way out. Shown before any Test or save. */
export function StoredSecretUnreadable({ children }: { children: ReactNode }) {
  return (
    <div
      role="alert"
      className="space-y-2 rounded-md border border-status-critical-border bg-status-critical-bg/40 px-3 py-2.5 text-sm text-status-critical"
    >
      <p>{children}</p>
      <SecretKeyRemedy />
    </div>
  );
}
