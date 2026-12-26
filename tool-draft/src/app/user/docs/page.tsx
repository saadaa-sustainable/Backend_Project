import Link from "next/link";
import { redirect } from "next/navigation";

import { DOCS, DocsShell, search } from "./shared";

/**
 * The documentation's front door: search results for `?q=`, otherwise a
 * redirect to a document. The documents themselves are pre-built pages
 * under `[slug]/`; only search runs per visit, and it is cheap.
 *
 * `?doc=<slug>` is the old address of a document and still works.
 */
export const metadata = {
  title: "Documentation",
  description: DOCS[0].blurb,
};

/** `searchParams` is a Promise in this version of Next and must be awaited
 *  — see node_modules/next/dist/docs/01-app/01-getting-started/03-layouts-and-pages.md. */
export default async function DocsPage({
  searchParams,
}: {
  searchParams: Promise<{ [key: string]: string | string[] | undefined }>;
}) {
  const params = await searchParams;
  const q = (typeof params.q === "string" ? params.q : "").trim().slice(0, 100);
  const terms = q.toLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) {
    redirect(`/user/docs/${(DOCS.find((d) => d.slug === params.doc) ?? DOCS[0]).slug}`);
  }

  const hits = await search(terms);
  const mark = new RegExp(`(${terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "ig");

  return (
    <DocsShell q={q} outline={[]}>
      <section aria-label="Search results">
        <p className="mb-4 text-sm text-text-secondary">
          {hits.length === 0 ? "No section contains" : `${hits.length} section${hits.length === 1 ? "" : "s"} for`}{" "}
          <strong className="text-text-primary">{q}</strong>
          {hits.length === 0 && ". Try fewer or different words"}.{" "}
          <Link href="/user/docs" className="text-text-link underline underline-offset-2">
            Clear search
          </Link>
        </p>
        <ul className="divide-y divide-border-soft">
          {hits.slice(0, 60).map((h, i) => (
            <li key={i} className="py-3">
              <a
                href={`/user/docs/${h.doc.slug}${h.id ? `#${h.id}` : ""}`}
                className="text-[15px] font-semibold text-text-link underline-offset-2 hover:underline"
              >
                {h.heading}
              </a>
              <span className="ml-2 text-[12px] text-text-tertiary">{h.doc.tab}</span>
              <p className="mt-1 text-[13.5px] leading-relaxed text-text-secondary">
                {h.snippet.split(mark).map((part, j) =>
                  j % 2 === 1 ? (
                    <mark key={j} className="rounded-sm bg-warning-bg px-0.5 text-text-primary">
                      {part}
                    </mark>
                  ) : (
                    part
                  ),
                )}
              </p>
            </li>
          ))}
        </ul>
        {hits.length > 60 && (
          <p className="mt-3 text-[13px] text-text-tertiary">Showing the first 60. Add a word to narrow it.</p>
        )}
      </section>
    </DocsShell>
  );
}
