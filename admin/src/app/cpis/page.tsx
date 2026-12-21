"use client";

import { Cpis } from "../user/analytics/Cpis";

/** CPIS on its own: the same section the Analytics dashboard shows (table,
 *  figures, and the Ads / Landing pages popup on each product), with no
 *  sidebar or other tabs, for people who only need this. */
export default function CpisStandalone() {
  return <Cpis />;
}
