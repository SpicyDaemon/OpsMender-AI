import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import GlobalError from "@/app/global-error";

function page(error: Error): string {
  return renderToStaticMarkup(<GlobalError error={error} unstable_retry={() => {}} />);
}

describe("GlobalError", () => {
  it("tells the user the app was updated when a script of the old build is gone", () => {
    const error = new Error("Failed to load chunk /_next/static/chunks/07sorpkmktryc.js");
    error.name = "ChunkLoadError";
    const html = page(error);
    expect(html).toContain("OpsMender was updated while this page was open.");
    expect(html).toContain("Reload page");
    expect(html).not.toContain("Try again");
  });

  it("keeps the general message for any other error", () => {
    const html = page(new Error("boom"));
    expect(html).toContain("The dashboard hit an unexpected error.");
    expect(html).toContain("Try again");
    expect(html).not.toContain("was updated");
  });
});
