import { Suspense } from "react";
import TripEditor from "@/components/trip-editor";

export default function EditPage() {
  return (
    <Suspense fallback={<p className="page text-muted">Loading…</p>}>
      <TripEditor />
    </Suspense>
  );
}
