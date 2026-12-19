export const IST_OFFSET_MIN = 330;

/** Today in Asia/Kolkata, whatever the viewer's own clock says. The store
 *  reports in IST, so the dashboard has to think in IST.
 *
 *  No getTimezoneOffset: getTime() is already epoch, so adding the browser's
 *  offset corrects a second time. That only showed in an IST browser, where
 *  between 00:00 and 05:30 the page asked for yesterday. */
export function istToday(): string {
  return new Date(Date.now() + IST_OFFSET_MIN * 60000).toISOString().slice(0, 10);
}
console.assert(/^\d{4}-\d{2}-\d{2}$/.test(istToday()), "istToday");
