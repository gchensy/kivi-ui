/** Data for the header's inbox: active alerts, versions awaiting approval, pending sign-ups. */

import { useQuery } from "@tanstack/react-query";

import { api } from "./api";
import type { AlertPage, Person, UserPage } from "./types";

/** A model or strategy version in review, from GET /reviews (administrators only). */
export interface ReviewItem {
  kind: "model" | "strategy";
  id: string;
  parent_id: string;
  code: string;
  name: string;
  name_en: string | null;
  version: number;
  submitter: Person | null;
  submitted_at: string | null;
}

const POLL = 60_000;

export function useInboxAlerts(enabled: boolean) {
  return useQuery({
    queryKey: ["alerts", "inbox"],
    queryFn: ({ signal }) => api<AlertPage>("/alerts?status=active&size=20", { signal }),
    enabled,
    refetchInterval: POLL,
  });
}

export function useReviews(enabled: boolean) {
  return useQuery({
    queryKey: ["reviews"],
    queryFn: ({ signal }) => api<ReviewItem[]>("/reviews", { signal }),
    enabled,
    refetchInterval: POLL,
  });
}

export function usePendingUsers(enabled: boolean) {
  return useQuery({
    queryKey: ["users", "pending-list"],
    queryFn: ({ signal }) => api<UserPage>("/users?status=pending&size=20", { signal }),
    enabled,
    refetchInterval: POLL,
  });
}

const SEEN_KEY = "kivi:inbox-seen";

/** Ids this browser has marked read. Storage may be blocked; then nothing stays read across reloads. */
export function readSeen(): Set<string> {
  try {
    return new Set(JSON.parse(window.localStorage.getItem(SEEN_KEY) ?? "[]") as string[]);
  } catch {
    return new Set();
  }
}

export function writeSeen(ids: Set<string>) {
  try {
    // Keep the newest few hundred; older ids belong to items long gone.
    window.localStorage.setItem(SEEN_KEY, JSON.stringify([...ids].slice(-300)));
  } catch {
    // Read state is a convenience; the inbox still works without it.
  }
}
