/** Data for the header's inbox: active alerts, versions awaiting approval, pending sign-ups. */

import { useQuery } from "@tanstack/react-query";
import { createContext, useContext } from "react";

import { api } from "./api";
import type { AlertPage, Person, User, UserPage } from "./types";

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

/**
 * The inbox's sources, each polled once a minute: the newest unresolved alerts and, for
 * administrators, versions awaiting their approval and pending sign-ups. Each page also carries
 * the counts the sidebar's badges show.
 *
 * Call it once, in the app frame, which provides it as `InboxContext`: every observer of a query
 * runs its own refetch timer, so a second caller (say, the bell in each page's header, mounted
 * anew on every navigation) would poll the same data again on a timer of its own.
 */
export function useInbox(user: User | undefined) {
  const isAdmin = user?.role === "admin";
  const alerts = useQuery({
    queryKey: ["alerts", "active"],
    queryFn: ({ signal }) => api<AlertPage>("/alerts?status=active&size=20", { signal }),
    enabled: !!user,
    refetchInterval: POLL,
  });
  const reviews = useQuery({
    queryKey: ["reviews"],
    queryFn: ({ signal }) => api<ReviewItem[]>("/reviews", { signal }),
    enabled: isAdmin,
    refetchInterval: POLL,
  });
  const users = useQuery({
    queryKey: ["users", "pending"],
    queryFn: ({ signal }) => api<UserPage>("/users?status=pending&size=20", { signal }),
    enabled: isAdmin,
    refetchInterval: POLL,
  });
  return { alerts, reviews, users };
}

export type Inbox = ReturnType<typeof useInbox>;

export const InboxContext = createContext<Inbox | null>(null);

/** The frame's inbox, or null outside the app frame. */
export function useInboxContext(): Inbox | null {
  return useContext(InboxContext);
}

// Read state is per person: someone else signing in on this browser starts with their own.
const seenKey = (userId: string) => `kivi:inbox-seen:${userId}`;
// Before read state was per person it was kept for the whole browser, under this key.
const SHARED_KEY = "kivi:inbox-seen";

/** Ids this person has marked read in this browser. Storage may be blocked; then nothing stays read across reloads. */
export function readSeen(userId: string): Set<string> {
  try {
    window.localStorage.removeItem(SHARED_KEY); // whose it was is unknown, so nobody inherits it
    return new Set(JSON.parse(window.localStorage.getItem(seenKey(userId)) ?? "[]") as string[]);
  } catch {
    return new Set();
  }
}

export function writeSeen(userId: string, ids: Set<string>) {
  try {
    // Keep the newest few hundred; older ids belong to items long gone.
    window.localStorage.setItem(seenKey(userId), JSON.stringify([...ids].slice(-300)));
  } catch {
    // Read state is a convenience; the inbox still works without it.
  }
}
