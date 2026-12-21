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

          <p>Every rupee Meta charges on a day is placed on a product by the steps below. Follow one ad from the top.</p>

          <div className="dam-flow" role="img" aria-label="Flowchart: how an ad's spend and its orders are attributed to products">
            <div className="dam-flow-two">
              <div className="dam-node dam-src"><b>Meta ad with spend that day</b><span>Spend as Meta reports it, by Indian day</span></div>
              <div className="dam-node dam-src"><b>Shopify order from a Meta ad</b><span>Its last click carries the ad&apos;s id · voided and cancelled orders left out</span></div>
            </div>
            <div className="dam-flow-two dam-arrows"><span>↓</span><span>↓</span></div>
            <div className="dam-flow-two">
              <div className="dam-node dam-ask"><b>1 · Does the ad itself name one product?</b><span>Asset code in the ad name → product code in the ad name → a tag set by hand</span></div>
              <div className="dam-node dam-src"><b>Open the order&apos;s lines</b><span>Each line&apos;s product = its master SKU · line value = quantity × price</span></div>
            </div>
            <div className="dam-branch">
              <div className="dam-yes"><i>Yes</i><div className="dam-node dam-good"><b>That product takes the ad&apos;s whole spend</b><span>&quot;Direct&quot;</span></div></div>
              <div className="dam-no"><i>No</i><span className="dam-down">↓</span></div>
            </div>
            <div className="dam-node dam-ask"><b>2 · Does the ad&apos;s landing page show one product?</b><span>A product page, or a collection holding a single product</span></div>
            <div className="dam-branch">
              <div className="dam-yes"><i>Yes</i><div className="dam-node dam-good"><b>That product takes the ad&apos;s whole spend</b><span>&quot;Direct&quot;</span></div></div>
              <div className="dam-no"><i>No</i><span className="dam-down">↓</span></div>
            </div>
            <div className="dam-node dam-ask"><b>3 · Did ads pointing at that page bring orders that day?</b><span>Mixed pages: Shop All, Best Sellers, home page, campaign collections</span></div>
            <div className="dam-branch">
              <div className="dam-yes"><i>Yes</i><div className="dam-node dam-share"><b>Shared across those orders</b><span>&quot;Shared&quot;</span></div></div>
              <div className="dam-no"><i>No, or the ad has no link</i><div className="dam-node dam-warn"><b>Shared across every Meta-ad order of the day</b><span>&quot;Fallback&quot; · if the day had no such order at all, the spend stays unplaced and is reported</span></div></div>
            </div>
            <div className="dam-arrows"><span>↓</span></div>
            <div className="dam-node dam-step"><b>Split a shared amount across its orders</b>
              <span><u>Equal / order:</u> amount ÷ number of orders</span>
              <span><u>Value-weighted:</u> amount × this order&apos;s value ÷ the value of all those orders</span></div>
            <div className="dam-arrows"><span>↓</span></div>
            <div className="dam-node dam-step"><b>Split each order&apos;s share across its lines</b><span>By line value. Example: ₹100 lands on a ₹600 order; a product worth ₹300 of it takes ₹50</span></div>
            <div className="dam-arrows"><span>↓</span></div>
            <div className="dam-node dam-out"><b>Product: spend, orders, units, sales</b>
              <span>Cost / order = spend ÷ orders</span><span>Cost / item sold (CPIS) = spend ÷ units</span><span>ROAS = sales ÷ spend</span></div>
          </div>

          <h3>Reading the two switches</h3>
          <ul>
            <li><b>Its share of spend</b> (default) is the flow above; every rupee is counted once, so products add up to Meta&apos;s total.</li>
            <li><b>Ads that name it</b> skips the flow: all the spend of ads with the product&apos;s code in their name. An ad naming two products counts in full for both, so don&apos;t add it up.</li>
            <li><b>Equal / order</b> or <b>Value-weighted</b> chooses how a shared amount is split across orders.</li>
          </ul>
          <p>The Landing pages view in a product&apos;s popup is separate: it groups ads by the product code in the ad name and uses Meta&apos;s own purchases, so its totals differ from the table&apos;s.</p>

          <button type="button" className="dam-how-close" onClick={() => how.current?.close()}>Close</button>
        </div>
      </dialog>
      <Cpis content={content} />
    </div>
  );
}
