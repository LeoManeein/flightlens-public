import { Suspense } from "react";
import TripView from "@/components/trip-view";

export default function TripPage() {
  return (
    <Suspense fallback={<p className="text-slate-500">Loading…</p>}>
      <TripView />
    </Suspense>
  );
}
