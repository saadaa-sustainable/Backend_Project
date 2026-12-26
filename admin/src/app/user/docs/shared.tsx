import { readFile } from "node:fs/promises";
import path from "node:path";

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

/**
 * Everything the documentation pages share: the list of documents, the
 * markdown renderer, the flowchart, the search and the page frame.
 *
 * The markdown is read from `public/docs/`, not from the repo's `docs/`
 * folder: Render builds this app with `rootDir: admin`, so anything above
 * that directory is outside the deployed tree. `prebuild` copies it in, so
 * `docs/mcp-connector.md` stays the single source and cannot drift from a
 * second copy committed here.
 *
 * A Server Component on purpose -- the file is read once on the server and
 * only HTML reaches the browser, so no markdown parser ships to the client.
 */

export interface Doc {
  slug: string;
  file: string;
  /** Absent when the document has no PDF; the download button is then hidden. */
  pdf?: string;
  title: string;
  /** Short label for the switcher; the title is too long to sit in a tab. */
  tab: string;
  blurb: string;
}

/** Every document the section serves. Adding one here is the whole change
 *  — but its markdown and PDF must also be added to `prebuild`/`predev` in
 *  package.json, or the file will be missing in the deployed tree and the
 *  page will render its "file is missing" notice instead. */
export const DOCS: Doc[] = [
  {
    slug: "knowledge-base",
    file: "knowledge-base.md",
    tab: "Knowledge base",
    title: "Dashboard knowledge base",
    blurb: "A working guide for someone new: what you need, how the dashboard works, how its tables are built, how to use it, and a reference for every section.",
  },
  {
    slug: "sop",
    file: "dashboard-sop.md",
    tab: "SOP",
    title: "Dashboard SOP: how it was built and the logic it runs on",
    blurb: "How the dashboard grew from its first commit to today, and the logic and flows behind every number it shows.",
  },
  {
    slug: "connector",
    file: "mcp-connector.md",
    pdf: "/docs/mcp-connector.pdf",
    tab: "Claude connector",
    title: "The SAADAA Analytics connector for Claude",
    blurb: "Connecting the read-only MCP connector, and how to prompt it so the answers are defensible.",
  },
  {
    slug: "first-click",
    file: "first-click-guide.md",
    pdf: "/docs/first-click-guide.pdf",
    tab: "First Click",
    title: "First Click attribution and customer journeys",
    blurb: "How a journey is reconstructed, what the two revenue columns each claim, and what the date range means on either setting.",
  },
];

/** Opens a new Claude conversation with a prompt already in the composer.
 *
 *  `?q=` fills the box, it does not send -- verified 2026-10-23. That is the
 *  behaviour we want here: the starter prompt names a date range the reader
 *  will usually need to change first.
 *
 *  The connector still has to be attached to their account. This link is a
 *  shortcut to the conversation, never a substitute for section 3. */
const CLAUDE_PROMPT: Record<string, string> = {
  connector:
    "List the analytics tools you can use for SAADAA, and tell me the latest date each dataset has data for.",
  "first-click":
    "Using the First Click section for the last 30 days at ad grain, show me the ads whose first-click ROAS is furthest ahead of their lifetime FC ROAS, and say which attribution basis you used.",
};

function claudeNew(slug: string): string {
  return "https://claude.ai/new?q=" + encodeURIComponent(CLAUDE_PROMPT[slug] ?? CLAUDE_PROMPT.connector);
}

/** Heading text -> the slug ReactMarkdown would not give us otherwise. */
export function slug(children: React.ReactNode): string {
  return String(children)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
}

/** Everything above the first horizontal rule is the lead, which the page
 *  header already states. Not every doc has a rule (first-click-guide.md has
 *  none), so the fallback drops everything above the first `## ` instead. */
export function bodyOf(markdown: string): string {
  return markdown.includes("\n---\n")
    ? markdown.slice(markdown.indexOf("\n---\n") + 5)
    : markdown.includes("\n## ")
      ? markdown.slice(markdown.indexOf("\n## ") + 1)
      : markdown;
}

export interface Hit {
  doc: Doc;
  heading: string;
  id: string;
  snippet: string;
}

/** Search every document, one hit per section that contains all the words.
 *  Runs on the server on each search: four files, read from disk, so there
 *  is no index to build or keep in step with the markdown. */
export async function search(terms: string[]): Promise<Hit[]> {
  const hits: Hit[] = [];
  for (const doc of DOCS) {
    let md: string;
    try {
      md = await readFile(path.join(process.cwd(), "public", "docs", doc.file), "utf8");
    } catch {
      continue;
    }
    let heading = doc.title;
    let id = "";
    let lines: string[] = [];
    let fenced = false;
    const flush = () => {
      // Link targets and table/markdown punctuation are noise in a snippet.
      const text = lines
        .join(" ")
        .replace(/\]\([^)]*\)/g, "]")
        .replace(/[`*|#[\]]|-{3,}/g, " ")
        .replace(/\s+/g, " ")
        .trim();
      const low = `${heading} ${text}`.toLowerCase();
      if (terms.every((t) => low.includes(t))) {
        const found = text.toLowerCase().indexOf(terms[0]);
        const at = Math.max(0, found - 70);
        hits.push({ doc, heading, id, snippet: (at > 0 ? "…" : "") + text.slice(at, at + 230) + "…" });
      }
      lines = [];
    };
    for (const line of bodyOf(md).split("\n")) {
      if (line.startsWith("```")) fenced = !fenced;
      const m = fenced ? null : /^(##|###) (.+)$/.exec(line);
      if (m) {
        flush();
        heading = m[2].replace(/[`*]/g, "").trim();
        id = slug(heading);
      } else {
        lines.push(line);
      }
    }
    flush();
  }
  // A section named after the words is a better answer than one that mentions them.
  const inHeading = (h: Hit) => (terms.every((t) => h.heading.toLowerCase().includes(t)) ? 0 : 1);
  return hits.sort((a, b) => inHeading(a) - inHeading(b));
}

/** Colour and label for each kind of box in a flowchart. */
const FLOW_KIND: Record<string, { label: string; box: string }> = {
  source: { label: "Source", box: "border-info-mid bg-info-bg" },
  step: { label: "", box: "border-border-primary bg-bg-white" },
  rule: { label: "Rule", box: "border-warning-border bg-warning-bg" },
  decision: { label: "Decision", box: "border-dashed border-text-secondary bg-bg-white" },
  table: { label: "Table", box: "border-border-mid bg-bg-muted" },
  screen: { label: "On screen", box: "border-success-mid bg-success-bg" },
};

/** Text with `code` spans, for inside a flowchart box. */
function flowText(text: string) {
  return text.split("`").map((part, i) =>
    i % 2 === 1 ? (
      <code key={i} className="rounded bg-bg-muted px-1 py-0.5 font-mono text-[0.88em]">
        {part}
      </code>
    ) : (
      part
    ),
  );
}

/** A flowchart drawn from a fenced `flow` block in the markdown.
 *
 *  One box per line, joined top to bottom by arrows. `(source)`, `(rule)`,
 *  `(table)` or `(screen)` in front of a line sets the kind of box; `? ` makes
 *  it a decision, and the `- label: outcome` lines under it are its branches,
 *  drawn side by side. Rendered on the server as plain HTML, so the charts
 *  are searchable and need no diagram library in the browser. */
function Flow({ text }: { text: string }) {
  const nodes: { kind: string; text: string; branches: { label: string; text: string }[] }[] = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const branch = /^- ([^:]+): (.+)$/.exec(line);
    if (branch && nodes.length > 0) {
      nodes[nodes.length - 1].branches.push({ label: branch[1], text: branch[2] });
      continue;
    }
    const kind = /^\((\w+)\) (.+)$/.exec(line);
    nodes.push(
      line.startsWith("? ")
        ? { kind: "decision", text: line.slice(2), branches: [] }
        : { kind: kind && FLOW_KIND[kind[1]] ? kind[1] : "step", text: kind && FLOW_KIND[kind[1]] ? kind[2] : line, branches: [] },
    );
  }
  return (
    <figure className="my-5 rounded-md border border-border-soft bg-bg-muted/40 px-4 py-5" aria-label="Flowchart">
      <ol className="mx-auto flex max-w-[620px] flex-col items-center">
        {nodes.map((n, i) => (
          <li key={i} className="flex w-full flex-col items-center">
            {i > 0 && (
              <span aria-hidden className="py-0.5 text-[15px] leading-none text-text-tertiary">
                ↓
              </span>
            )}
            <div className={`w-full rounded-md border px-3.5 py-2 text-center text-[13px] leading-snug text-text-primary ${FLOW_KIND[n.kind].box}`}>
              {FLOW_KIND[n.kind].label && (
                <span className="mb-0.5 block text-[10px] font-semibold uppercase tracking-wide text-text-tertiary">
                  {FLOW_KIND[n.kind].label}
                </span>
              )}
              {flowText(n.text)}
            </div>
            {n.branches.length > 0 && (
              <ul className="mt-1.5 flex w-full flex-wrap justify-center gap-2">
                {n.branches.map((b, j) => (
                  <li
                    key={j}
                    className="min-w-[130px] flex-1 rounded-md border border-border-primary bg-bg-white px-3 py-1.5 text-center text-[12.5px] leading-snug text-text-primary"
                  >
                    <span className="mb-0.5 block text-[10.5px] font-semibold text-text-secondary">↳ {b.label}</span>
                    {flowText(b.text)}
                  </li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ol>
    </figure>
  );
}

export type Outline = { level: 2 | 3; text: string }[];

/** A document's body and its outline. The outline is read from the body's
 *  own headings, so it cannot drift from what is rendered. Fenced blocks are
 *  skipped: a `## ` inside one is code, not a heading. */
export async function loadDoc(doc: Doc): Promise<{ body: string | null; outline: Outline }> {
  let body: string | null = null;
  try {
    body = bodyOf(await readFile(path.join(process.cwd(), "public", "docs", doc.file), "utf8"));
  } catch {
    body = null;
  }
  const outline: Outline = [];
  let fenced = false;
  for (const line of (body ?? "").split("\n")) {
    if (line.startsWith("```")) fenced = !fenced;
    const m = fenced ? null : /^(##|###) (.+)$/.exec(line);
    if (m) outline.push({ level: m[1] === "##" ? 2 : 3, text: m[2].replace(/[`*]/g, "").trim() });
  }
  return { body, outline };
}

/** The frame every documentation page sits in: side outline, the paper,
 *  the document tabs and the search bar. */
export function DocsShell({
  current,
  q,
  outline,
  children,
}: {
  current?: string;
  q: string;
  outline: Outline;
  children: React.ReactNode;
}) {
  return (
    <div className="min-h-full bg-bg-muted">
      <div className="mx-auto flex w-full max-w-[1180px] items-start gap-8 px-6 py-8">
        {outline.length > 0 && (
          <nav
            aria-label="Document outline"
            className="sticky top-6 hidden max-h-[calc(100vh-3rem)] w-60 shrink-0 overflow-y-auto pr-2 lg:block"
          >
            <p className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-text-tertiary">Outline</p>
            <ul className="space-y-0.5 border-l border-border-primary">
              {outline.map((o, i) => (
                <li key={i}>
                  <a
                    href={`#${slug(o.text)}`}
                    className={`-ml-px block border-l border-transparent py-1 leading-snug transition-colors hover:border-text-primary hover:text-text-primary ${
                      o.level === 2
                        ? "pl-3 text-[13px] font-medium text-text-primary"
                        : "pl-6 text-[12.5px] text-text-secondary"
                    }`}
                  >
                    {o.text}
                  </a>
                </li>
              ))}
            </ul>
          </nav>
        )}
        <div className="min-w-0 flex-1 rounded-sm border border-border-primary bg-bg-white px-8 py-10 shadow-sm sm:px-14 sm:py-12">
          <nav className="mb-6 flex flex-wrap gap-1.5" aria-label="Documents">
            {DOCS.map((d) => (
              <a
                key={d.slug}
                href={`/user/docs/${d.slug}`}
                aria-current={d.slug === current ? "page" : undefined}
                className={`rounded-md px-3 py-1.5 text-[13px] font-medium transition-colors ${
                  d.slug === current
                    ? "bg-text-primary text-bg-white"
                    : "border border-border-primary bg-bg-white text-text-secondary hover:bg-bg-muted"
                }`}
              >
                {d.tab}
              </a>
            ))}
          </nav>
          <form action="/user/docs" method="get" role="search" className="mb-6 flex gap-2">
            <input
              type="search"
              name="q"
              defaultValue={q}
              aria-label="Search the documentation"
              placeholder="Search all documentation: a section, table, script or term"
              className="min-w-0 flex-1 rounded-md border border-border-primary bg-bg-white px-3 py-2 text-sm text-text-primary placeholder:text-text-tertiary"
            />
            <button
              type="submit"
              className="rounded-md bg-text-primary px-3.5 py-2 text-sm font-medium text-bg-white transition-opacity hover:opacity-90"
            >
              Search
            </button>
          </form>
          {children}
        </div>
      </div>
    </div>
  );
}

/** One document: its header and its rendered markdown. */
export function DocBody({ doc, body }: { doc: Doc; body: string | null }) {
  return (
    <>
      <header className="mb-8 border-b border-border-primary pb-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <h1 className="text-2xl font-semibold tracking-tight text-text-primary">{doc.title}</h1>
            <p className="mt-1.5 max-w-2xl text-sm text-text-secondary">{doc.blurb}</p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {doc.pdf && (
              <a
                href={doc.pdf}
                download
                className="rounded-md border border-border-primary bg-bg-white px-3.5 py-2 text-sm font-medium text-text-primary transition-colors hover:bg-bg-muted"
              >
                ↓ Download PDF
              </a>
            )}
            <a
              href={claudeNew(doc.slug)}
              target="_blank"
              rel="noopener noreferrer"
              className="rounded-md bg-text-primary px-3.5 py-2 text-sm font-medium text-bg-white transition-opacity hover:opacity-90"
            >
              Open in Claude →
            </a>
          </div>
        </div>
      </header>

      {body === null ? (
        <p className="rounded-md border border-warning-border bg-warning-bg px-4 py-3 text-sm text-warning-text">
          The documentation file is missing. It is copied in by the <code>prebuild</code> step from{" "}
          <code>docs/{doc.file}</code> at the repository root.
        </p>
      ) : (
        <article className="text-[14.5px] leading-relaxed text-text-primary">
          <ReactMarkdown
            remarkPlugins={[remarkGfm]}
            components={{
              h1: ({ children }) => (
                <h2 className="mt-10 border-b border-border-primary pb-2 text-xl font-semibold tracking-tight">
                  {children}
                </h2>
              ),
              h2: ({ children }) => (
                <h2
                  id={slug(children)}
                  className="mt-10 scroll-mt-6 border-b border-border-primary pb-2 text-lg font-semibold tracking-tight"
                >
                  {children}
                </h2>
              ),
              h3: ({ children }) => (
                <h3 id={slug(children)} className="mt-7 scroll-mt-6 text-[15px] font-semibold">
                  {children}
                </h3>
              ),
              a: ({ href, children }) => (
                <a
                  href={href}
                  // A link out of the dashboard (GitHub source) must not replace the page being read.
                  {...(href?.startsWith("http") ? { target: "_blank", rel: "noopener noreferrer" } : {})}
                  className="text-text-link underline underline-offset-2"
                >
                  {children}
                </a>
              ),
              ul: ({ children }) => <ul className="my-3 list-disc space-y-1 pl-6">{children}</ul>,
              ol: ({ children }) => <ol className="my-3 list-decimal space-y-1 pl-6">{children}</ol>,
              hr: () => <hr className="my-9 border-border-soft" />,
              // Markdown paths are relative to docs/, which prebuild copies
              // to public/docs/. The page lives at /user/docs, so a bare
              // relative src would resolve against /user/ and 404.
              img: ({ src, alt }) => (
                <figure className="my-5">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={typeof src === "string" && !/^(https?:|\/)/.test(src) ? `/docs/${src}` : (src as string)}
                    alt={alt ?? ""}
                    className="w-full rounded-md border border-border-primary"
                  />
                  {alt ? (
                    <figcaption className="mt-1.5 text-[12.5px] italic text-text-tertiary">{alt}</figcaption>
                  ) : null}
                </figure>
              ),
              // react-markdown wraps a lone image in <p>; a <figure> inside a
              // <p> is invalid and React will warn. Unwrap that case.
              p: ({ children }) => {
                const only = Array.isArray(children) ? children.filter((c) => c !== "\n") : [children];
                const isFigure =
                  only.length === 1 &&
                  typeof only[0] === "object" &&
                  (only[0] as { type?: unknown })?.type !== undefined &&
                  (only[0] as { props?: { alt?: unknown } })?.props?.alt !== undefined;
                return isFigure ? <>{children}</> : <p className="my-3">{children}</p>;
              },
              // A quoted block in this document is always a caution, never a
              // citation -- so it reads as one.
              blockquote: ({ children }) => (
                <blockquote className="my-4 rounded-r-md border-l-[3px] border-warning-border bg-warning-bg px-4 py-2.5 text-[14px] text-text-primary">
                  {children}
                </blockquote>
              ),
              table: ({ children }) => (
                <div className="my-4 overflow-x-auto rounded-md border border-border-primary">
                  <table className="w-full border-collapse text-[13px]">{children}</table>
                </div>
              ),
              thead: ({ children }) => <thead className="bg-bg-muted">{children}</thead>,
              th: ({ children }) => (
                <th className="border-b border-border-primary px-3 py-2 text-left font-semibold text-text-primary">
                  {children}
                </th>
              ),
              td: ({ children }) => (
                <td className="border-b border-border-soft px-3 py-2 align-top text-text-primary">{children}</td>
              ),
              // Inside a fenced block the chip styling has to go: a light
              // pill on the dark <pre> reads as a nested box. react-markdown
              // gives fenced code a `language-*` class and inline code none,
              // which is the only thing that distinguishes them here.
              code: ({ className, children }) => {
                const fenced = typeof className === "string" && className.includes("language-");
                return fenced ? (
                  <code className={className}>{children}</code>
                ) : (
                  <code className="rounded bg-bg-muted px-1.5 py-0.5 font-mono text-[0.86em] text-text-primary">
                    {children}
                  </code>
                );
              },
              pre: ({ children }) => {
                // A fenced `flow` block is a flowchart, not code to show.
                const code = (children as { props?: { className?: string; children?: unknown } })?.props;
                return code?.className?.includes("language-flow") ? (
                  <Flow text={String(code.children)} />
                ) : (
                  <pre className="my-4 overflow-x-auto rounded-md bg-slate-900 p-4 font-mono text-[12.5px] leading-relaxed text-slate-100">
                    {children}
                  </pre>
                );
              },
            }}
          >
            {body}
          </ReactMarkdown>
        </article>
      )}
    </>
  );
}
