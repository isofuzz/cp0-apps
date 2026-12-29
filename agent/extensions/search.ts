/**
 * pi extension: a "search" tool backed by a SearXNG instance.
 *
 * The instance URL comes from SEARXNG_URL: the environment variable (or
 * CP0_SEARXNG_URL), else a SEARXNG_URL=... line in ~/.config/cp0/settings or
 * ~/.config/cp0/settings.d/*.conf, the same files cp0.setting() reads. There is no default; without it the
 * tool returns an error saying what to set.
 */

import { readdirSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const CONF_DIR = join(homedir(), ".config", "cp0");
const SEARXNG_ALLOW_INSECURE = process.env.SEARXNG_ALLOW_INSECURE !== "0"; // default: allow self-signed certs

// Read on every call so an edit to the settings file applies without a restart.
function searxngUrl(): string | undefined {
  const env = process.env.SEARXNG_URL || process.env.CP0_SEARXNG_URL;
  if (env) return env;
  let layers: string[] = [];
  try {
    layers = readdirSync(join(CONF_DIR, "settings.d")).filter((f) => f.endsWith(".conf")).sort()
      .map((f) => join(CONF_DIR, "settings.d", f));
  } catch {
    // no settings.d
  }
  for (const file of [join(CONF_DIR, "settings"), ...layers]) {
    try {
      for (const line of readFileSync(file, "utf8").split("\n")) {
        const eq = line.indexOf("=");
        if (eq > 0 && line.slice(0, eq).trim() === "SEARXNG_URL") {
          const value = line.slice(eq + 1).trim().replace(/^(["'])(.*)\1$/, "$2");
          if (value) return value;
        }
      }
    } catch {
      // file missing
    }
  }
  return undefined;
}

export default function searchExtension(pi: ExtensionAPI) {
  pi.registerTool({
    name: "search",
    label: "Web Search",
    description:
      "Search the web using a SearXNG instance. Returns search results with titles, URLs, and descriptions. Use this when you need to look up information online, find documentation, downloads, or current information you don't have access to.",
    promptSnippet: "Search the web for up-to-date information",
    promptGuidelines: [
      "Use search when the user asks about current information, downloads, documentation, or anything you don't know offhand.",
      "search returns results with titles, URLs and snippets. To read more, open a promising URL with fetch.",
    ],
    parameters: Type.Object({
      query: Type.String({ description: "Search query" }),
      categories: Type.Optional(
        Type.String({
          description:
            "Comma-separated SearXNG categories to search (e.g. 'general', 'images', 'news', 'it', 'science', 'files'). Defaults to 'general'.",
        }),
      ),
      page: Type.Optional(
        Type.Number({ description: "Page number (1-based). Defaults to 1.", minimum: 1 }),
      ),
      language: Type.Optional(Type.String({ description: "Language code (e.g. 'en', 'de', 'fr')" })),
    }),
    async execute(_toolCallId, params, signal) {
      const SEARXNG_BASE_URL = searxngUrl();
      if (!SEARXNG_BASE_URL) {
        return {
          content: [
            {
              type: "text",
              text: "search is not set up: add SEARXNG_URL=https://your-searxng to ~/.config/cp0/settings (or set the SEARXNG_URL environment variable).",
            },
          ],
          details: { error: true },
          isError: true,
        };
      }
      const url = new URL("/search", SEARXNG_BASE_URL);
      url.searchParams.set("q", params.query);
      url.searchParams.set("format", "json");
      if (params.categories) url.searchParams.set("categories", params.categories);
      if (params.page) url.searchParams.set("pageno", String(params.page));
      if (params.language) url.searchParams.set("language", params.language);

      let response: Response;
      try {
        // Self-hosted instances often use self-signed certificates, so TLS
        // verification is off unless SEARXNG_ALLOW_INSECURE=0.
        const fetchOptions: RequestInit = {
          signal,
          headers: { Accept: "application/json" },
        };

        if (SEARXNG_ALLOW_INSECURE && url.protocol === "https:") {
          // Node's fetch (undici) has no per-request option for this, so set
          // NODE_TLS_REJECT_UNAUTHORIZED around the call and restore it after.
          const prevTls = process.env.NODE_TLS_REJECT_UNAUTHORIZED;
          process.env.NODE_TLS_REJECT_UNAUTHORIZED = "0";
          try {
            response = await fetch(url.toString(), fetchOptions);
          } finally {
            if (prevTls === undefined) {
              delete process.env.NODE_TLS_REJECT_UNAUTHORIZED;
            } else {
              process.env.NODE_TLS_REJECT_UNAUTHORIZED = prevTls;
            }
          }
        } else {
          response = await fetch(url.toString(), fetchOptions);
        }
      } catch (err: any) {
        return {
          content: [
            {
              type: "text",
              text: `Error connecting to SearXNG at ${SEARXNG_BASE_URL}: ${err.message}`,
            },
          ],
          details: { error: true },
          isError: true,
        };
      }

      if (!response.ok) {
        return {
          content: [
            {
              type: "text",
              text: `SearXNG returned HTTP ${response.status}: ${response.statusText}`,
            },
          ],
          details: { error: true },
          isError: true,
        };
      }

      const data = (await response.json()) as any;

      const results: Array<{ title: string; url: string; description?: string }> = data.results ?? [];
      const suggestions: string[] = data.suggestions ?? [];

      if (results.length === 0) {
        return {
          content: [{ type: "text", text: `No results found for "${params.query}".` }],
          details: { query: params.query, resultCount: 0 },
        };
      }

      const lines: string[] = [
        `Search results for "${params.query}" (${results.length} results):`,
        "",
      ];

      for (let i = 0; i < results.length; i++) {
        const r = results[i];
        lines.push(`${i + 1}. **${r.title ?? "(untitled)"}**`);
        lines.push(`   ${r.url}`);
        if (r.description || r.content) {
          lines.push(`   ${r.description || r.content}`);
        }
        lines.push("");
      }

      if (suggestions.length > 0) {
        lines.push("Suggestions: " + suggestions.join(", "));
      }

      return {
        content: [{ type: "text", text: lines.join("\n") }],
        details: {
          query: params.query,
          resultCount: results.length,
          suggestions,
        },
      };
    },
  });
}