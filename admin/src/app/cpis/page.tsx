"use client";

import { useEffect, useState } from "react";
import { fetchCpisContentPipeline, type ContentPipelineSku } from "@/lib/api";
import { Cpis } from "../user/analytics/Cpis";
import "./dam.css";

/** CPIS on its own page, in the DAM's look (ecru, black and yellow; see
 *  dam.css), with the content project's video, graphic and brief counts
 *  added to the table. Same component as the Analytics dashboard's CPIS. */
export default function CpisStandalone() {
  const [content, setContent] = useState<Record<string, ContentPipelineSku>>({});
  // The counts are an extra: if they fail, the dashboard still shows, with dashes.
  useEffect(() => { fetchCpisContentPipeline().then(setContent).catch(() => {}); }, []);
  return (
    <div className="dam-theme">
      <header className="dam-banner">
        <p className="dam-kicker">Saadaa · Product</p>
        <h1>CPIS</h1>
        <p className="dam-lead">Cost per incremental sale by product, with each product&apos;s ads, landing pages and content pipeline.</p>
      </header>
      <Cpis content={content} />
    </div>
  );
}
