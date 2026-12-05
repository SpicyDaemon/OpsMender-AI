import { describe, expect, it } from "vitest";
import { configFlag } from "./configFlag";

describe("configFlag", () => {
  it("reads the text a legacy row stores the way the server does", () => {
    expect(configFlag("false")).toBe(false);
    expect(configFlag("FALSE", true)).toBe(false);
    expect(configFlag("0", true)).toBe(false);
    expect(configFlag("true")).toBe(true);
    expect(configFlag(1)).toBe(true);
  });

  it("keeps booleans and falls back when the value says nothing", () => {
    expect(configFlag(true)).toBe(true);
    expect(configFlag(false, true)).toBe(false);
    expect(configFlag(undefined)).toBe(false);
    expect(configFlag(null, true)).toBe(true);
    expect(configFlag("maybe", true)).toBe(true);
  });
});
