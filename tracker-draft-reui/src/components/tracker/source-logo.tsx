import Image from "next/image";

// Brand marks from Simple Icons (CC0), in each brand's own colour.
// Kwikchat publishes no mark of its own there; it carries WhatsApp's, the channel it sends on.
const FILE: Record<string, string> = {
  Shopify: "shopify", "Meta Ads": "meta", "Google Ads": "googleads", "Google Analytics 4": "googleanalytics", GA4: "googleanalytics",
  Kwikchat: "whatsapp", "Google Sheets": "googlesheets",
};

/** A source's logo. Decorative: the name is always written beside it. */
export function SourceLogo({ name, className = "size-5" }: { name: string; className?: string }) {
  const file = FILE[name];
  return file ? <Image src={`/logos/${file}.svg`} alt="" width={20} height={20} unoptimized className={`shrink-0 ${className}`} /> : null;
}
