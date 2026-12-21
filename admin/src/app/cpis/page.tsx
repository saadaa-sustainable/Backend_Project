"use client";

import { useEffect, useRef, useState } from "react";
import { fetchCpisContentPipeline, type ContentPipelineSku } from "@/lib/api";
import { Cpis } from "../user/analytics/Cpis";
import "./dam.css";

/** CPIS on its own page, in the DAM's look (ecru, black and yellow; see
 *  dam.css), with the content project's video, graphic and brief counts
 *  added to the table. Same component as the Analytics dashboard's CPIS. */
export default function CpisStandalone() {
  const [content, setContent] = useState<Record<string, ContentPipelineSku>>({});
  const how = useRef<HTMLDialogElement>(null);
  // The counts are an extra: if they fail, the dashboard still shows, with dashes.
  useEffect(() => { fetchCpisContentPipeline().then(setContent).catch(() => {}); }, []);
  return (
    <div className="dam-theme">
      <header className="dam-banner">
        <div className="dam-banner-row">
          <div>
            <p className="dam-kicker">Saadaa · Product</p>
            <h1>CPIS</h1>
            <p className="dam-lead">Cost per incremental sale by product, with each product&apos;s ads, landing pages and content pipeline.</p>
          </div>
          <button type="button" className="dam-info-btn" aria-haspopup="dialog" onClick={() => how.current?.showModal()}>
            <span aria-hidden>i</span> How products and spend are attributed
          </button>
        </div>
      </header>
      {/* Native dialog: Escape and the backdrop close it, focus is trapped. */}
      <dialog ref={how} className="dam-how" aria-labelledby="dam-how-title" onClick={(e) => e.target === how.current && how.current.close()}>
        <div className="dam-how-body">
          <h2 id="dam-how-title">How products and spend are attributed</h2>

          <h3>1. Which product an ad belongs to</h3>
          <p>Read from the ad itself, in this order. The first that gives one product wins.</p>
          <ol>
            <li><b>Asset code in the ad name</b> (for example GAD-Jan-710), when that asset is registered to one product.</li>
            <li><b>Product code in the ad name</b> (for example SMCP), when the name holds one product code.</li>
            <li><b>A tag set by hand</b>, under &quot;Ads to tag by hand&quot;.</li>
            <li><b>No product yet:</b> the ad is counted under &quot;Needs a product tag&quot; and placed by its landing page until someone tags it.</li>
          </ol>
          <p>An ad naming several products is never split by its name; it waits for a tag.</p>

          <h3>2. Which orders count</h3>
          <p>An order is credited to an ad when its last click carries that ad&apos;s id. Orders that name no ad can&apos;t carry spend; the &quot;Meta orders&quot; tile shows how many those are.</p>

          <h3>3. How an ad&apos;s spend reaches a product</h3>
          <p>&quot;Its share of spend&quot; (the default) follows the ad&apos;s landing page:</p>
          <ul>
            <li><b>The page shows one product:</b> that product takes the ad&apos;s whole spend.</li>
            <li><b>The page shows several products:</b> the spend is shared by the orders the ad brought, and inside each order by each product&apos;s share of the order value.</li>
            <li><b>No link, or no order:</b> the spend is shared across all Meta ad orders.</li>
          </ul>
          <p>Example: an ad costs ₹1,000 and brings 10 orders, so ₹100 an order. If one order is worth ₹600 and this product is ₹300 of it, the product takes ₹50. Every rupee is counted once, so these add up to Meta&apos;s total.</p>
          <p>&quot;Ads that name it&quot; is the simpler view: all the spend of ads with the product&apos;s code in their name. An ad naming two products counts in full for both, so don&apos;t add this view up.</p>

          <h3>4. Equal / order or Value-weighted</h3>
          <ul>
            <li><b>Equal / order:</b> an ad&apos;s spend is split equally across its orders, then inside each order by product value.</li>
            <li><b>Value-weighted:</b> each day&apos;s spend is split by product revenue that day. A product with 74% of the ad&apos;s revenue takes 74% of its spend.</li>
          </ul>

          <h3>5. The Landing pages view in the popup</h3>
          <p>That view groups a product&apos;s ads by product code in the ad name only, and uses Meta&apos;s own purchases, so its totals differ from the table&apos;s.</p>

          <button type="button" className="dam-how-close" onClick={() => how.current?.close()}>Close</button>
        </div>
      </dialog>
      <Cpis content={content} />
    </div>
  );
}
