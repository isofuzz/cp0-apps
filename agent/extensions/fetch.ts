/**
 * pi extension: a "fetch" tool that reads a URL and returns its content as text.
 *
 * Uses Node's built-in fetch(), with no browser. HTML is reduced to text, JSON
 * is pretty-printed, anything else is returned as it comes.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const MAX_CONTENT = 50 * 1024; // 50 KB
const TIMEOUT_MS = 15_000;

function truncate(output: string): string {
  const bytes = Buffer.byteLength(output, "utf8");
  if (bytes <= MAX_CONTENT) return output;
  let truncated = output;
  while (Buffer.byteLength(truncated, "utf8") > MAX_CONTENT) {
    const cut = truncated.indexOf("\n", Math.floor(truncated.length * 0.1));
    truncated = cut === -1 ? truncated.slice(1000) : truncated.slice(cut + 1);
  }
  return truncated + `\n\n[Content truncated. Full response was ${Math.round(bytes / 1024)}KB.]`;
}

/** Rough HTML to text: strip tags, collapse whitespace. Good enough for docs pages. */
function htmlToText(html: string): string {
  let text = html.replace(/<script[\s\S]*?<\/script>/gi, "");
  text = text.replace(/<style[\s\S]*?<\/style>/gi, "");
  text = text.replace(/<[^>]+>/g, " ");
  text = text.replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'");
  text = text.replace(/\s+/g, " ").trim();
  return text;
}

export default function fetchExtension(pi: ExtensionAPI) {
  pi.registerTool({
    name: "fetch",
    label: "Fetch",
    description:
      "Fetch a URL and return its content as text. Works with HTML pages (extracts readable text), " +
      "JSON APIs and plain text. It does not run JavaScript, so it only sees static content " +
      "and API responses.",
    promptSnippet: "Fetch a URL to read its content",
    promptGuidelines: [
      "Use fetch to read a specific URL: documentation pages, API responses, raw files on GitHub.",
      "Don't use fetch to search; use the search tool.",
      "For pages that need JavaScript rendering, note that fetch only gets the static HTML.",
    ],
    parameters: Type.Object({
      url: Type.String({ description: "URL to fetch" }),
      raw: Type.Optional(
        Type.Boolean({
          description: "Return raw content without HTML stripping. Useful for JSON APIs. Defaults to false.",
        }),
      ),
    }),

    async execute(_toolCallId, params, signal) {
      let response: Response;
      try {
        response = await fetch(params.url, {
          signal: AbortSignal.timeout(TIMEOUT_MS),
          redirect: "follow",
          headers: {
            "User-Agent": "pi-fetch/1.0",
            Accept: "text/html,application/xhtml+xml,application/json,text/plain,*/*",
          },
        });
      } catch (err: any) {
        return {
          content: [{ type: "text", text: `Fetch failed: ${err.message}` }],
          isError: true,
        };
      }

      if (!response.ok) {
        return {
          content: [{ type: "text", text: `HTTP ${response.status} ${response.statusText} for ${params.url}` }],
          isError: true,
        };
      }

      const contentType = response.headers.get("content-type") ?? "";
      const body = await response.text();

      // JSON, pretty-printed
      if (contentType.includes("application/json") || params.raw) {
        try {
          const json = JSON.parse(body);
          return {
            content: [{ type: "text", text: truncate(JSON.stringify(json, null, 2)) }],
            details: { url: params.url, status: response.status, contentType },
          };
        } catch {
          // Not valid JSON, fall through
        }
      }

      // HTML, reduced to text
      if (contentType.includes("text/html") && !params.raw) {
        const text = htmlToText(body);
        return {
          content: [{ type: "text", text: truncate(text) }],
          details: { url: params.url, status: response.status, contentType },
        };
      }

      // Plain text or anything else
      return {
        content: [{ type: "text", text: truncate(body) }],
        details: { url: params.url, status: response.status, contentType },
      };
    },
  });
}