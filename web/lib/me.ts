"use client";
import { useEffect, useState } from "react";
import { api, Me } from "@/lib/api";

let asked: Promise<Me> | null = null;
/** Who is signed in, asked once per page load. After saving or deleting a key, load the page anew. */
const getMe = () => asked ??= api<Me>("/api/me").catch((e) => { asked = null; throw e; });

/** Ask again on the next page, after something here changed. */
export const forgetMe = () => { asked = null; };

export function useMe(): Me | null {
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => { getMe().then(setMe).catch(() => {}); }, []);
  return me;
}
