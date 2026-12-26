import { notFound } from "next/navigation";

import { DOCS, DocBody, DocsShell, loadDoc } from "../shared";

/**
 * One document, built once at deploy time.
 *
 * These pages used to be rendered on every visit. The knowledge base and
 * the SOP are large enough that this took about ten seconds on the live
 * server, and overlapping visits queued until they timed out. Nothing on
 * the page depends on the visitor, so it is generated ahead of time and
 * served as a file.
 */
export const dynamicParams = false;

export function generateStaticParams() {
  return DOCS.map((d) => ({ slug: d.slug }));
}

export const metadata = {
  title: "Documentation",
  description: DOCS[0].blurb,
};

export default async function DocPage({ params }: { params: Promise<{ slug: string }> }) {
  const { slug } = await params;
  const doc = DOCS.find((d) => d.slug === slug);
  if (!doc) notFound();
  const { body, outline } = await loadDoc(doc);
  return (
    <DocsShell current={doc.slug} q="" outline={outline}>
      <DocBody doc={doc} body={body} />
    </DocsShell>
  );
}
