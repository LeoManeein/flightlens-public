import { Suspense } from "react";
import TripView from "@/components/trip-view";

export default function TripPage() {
  return (
    <Suspense fallback={<p className="page text-muted">Loading this trip…</p>}>
      <TripView />
    </Suspense>
  );
}
