import fs from "node:fs";
import path from "node:path";
import postcss from "postcss";
import tailwindcss from "tailwindcss";
import { describe, expect, it } from "vitest";
import tailwindConfig from "../tailwind.config";

describe("Tailwind content scanning for plugin_repo", () => {
  it("includes src/plugin_repo in tailwind.config.ts content globs", () => {
    expect(tailwindConfig.content).toContain("./src/plugin_repo/**/*.{js,ts,jsx,tsx,mdx}");
  });

  it("emits utility classes used in src/plugin_repo when compiling utilities", async () => {
    const themeRoot = path.resolve(__dirname, "..");
    const pluginGlob = tailwindConfig.content.find((entry) =>
      entry.includes("src/plugin_repo")
    );
    expect(pluginGlob).toBe("./src/plugin_repo/**/*.{js,ts,jsx,tsx,mdx}");

    const prevCwd = process.cwd();
    process.chdir(themeRoot);
    try {
      const result = await postcss([
        tailwindcss({
          ...tailwindConfig,
          content: [pluginGlob!],
        }),
      ]).process("@tailwind utilities;", {
        from: path.join(themeRoot, "src/app/globals.css"),
      });
      // Used by ResearchFollowUp.tsx in src/plugin_repo/intelligent-search/
      expect(result.css).toContain("focus-visible\\:ring-2:focus-visible");
      expect(result.css).toContain("min-h-11");
    } finally {
      process.chdir(prevCwd);
    }
  }, 25_000);
});
