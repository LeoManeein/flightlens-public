import { Suspense } from "react";
import TripEditor from "@/components/trip-editor";

export default function EditPage() {
  return (
    <Suspense fallback={<p className="text-slate-500">Loading…</p>}>
      <TripEditor />
    </Suspense>
  );
}
