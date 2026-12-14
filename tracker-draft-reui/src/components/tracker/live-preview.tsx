"use client";

import { Badge } from "@/components/reui/badge";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { hh, inr, num, useApi, x2, type Rec } from "@/lib/tracker";

/** Today's own figures, so the landing page shows the product working rather than a picture of it. */
export function LivePreview() {
  const { data, error } = useApi<Rec>("hourly-tracker?compare=false");
  const t: Rec = data?.today ?? {};
  const tiles: [string, string][] = [["Total sales", inr(t.revenue)], ["Ad spend", inr(t.spend)], ["Blended ROAS", x2(t.mer)], ["Orders", num(t.orders)]];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Today so far</CardTitle>
        <CardDescription>{error && !data ? "The tracker API is not answering right now." : data ? `Through ${hh(data.latest_hour ?? 0)} IST, straight from the connected sources.` : "Loading the live figures…"}</CardDescription>
        <CardAction><Badge size="sm" variant={data ? "success-light" : "secondary"}>{data ? "Live" : "Offline"}</Badge></CardAction>
      </CardHeader>
      <CardContent className="grid grid-cols-2 gap-x-6 gap-y-4">
        {tiles.map(([label, value]) => (
          <div key={label} className="flex flex-col gap-0.5">
            <span className="text-xs text-muted-foreground">{label}</span>
            {data ? <span className="text-2xl font-semibold tracking-tight tabular-nums">{value}</span> : <Skeleton className="h-8 w-28" />}
          </div>
        ))}
      </CardContent>
    </Card>
  );
}
