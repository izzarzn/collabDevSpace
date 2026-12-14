import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, readStream, session } from "./api";
import type { Manifest } from "./types";

const RECONNECT_MS = 3000;

export const useMe = () => useQuery({ queryKey: ["me"], queryFn: api.me, staleTime: Infinity });
export const useSettings = () => useQuery({ queryKey: ["settings"], queryFn: api.settings, staleTime: Infinity });
export const usePipeline = () => useQuery({ queryKey: ["pipeline"], queryFn: api.pipeline, staleTime: Infinity });

/** The value once it has stopped changing for `ms`, e.g. a URL while the user types it. */
export function useDebounced<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

/** Follows the global event stream and refreshes builds when anything changes. Returns whether it is connected. */
export function useLiveEvents(): boolean {
  const client = useQueryClient();
  const [live, setLive] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    let after = 0;
    let timer: number | undefined;
    const refresh = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        void client.invalidateQueries({ queryKey: ["runs"] });
        void client.invalidateQueries({ queryKey: ["run"] });
      }, 300);
    };
    (async () => {
      while (!controller.signal.aborted && session.token()) {
        try {
          await readStream(`/api/stream?after=${after}`, controller.signal, (_type, data) => {
            setLive(true);
            const event = JSON.parse(data) as { id: number };
            after = Math.max(after, event.id);
            refresh();
          });
        } catch {
          if (controller.signal.aborted) return;
        }
        setLive(false);
        await new Promise((r) => setTimeout(r, RECONNECT_MS));
      }
    })();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [client]);
  return live;
}

/** The run's ui_manifest.json, pushed by the server whenever it is re-rendered. */
export function useManifest(runId: string): Manifest | null {
  const [manifest, setManifest] = useState<Manifest | null>(null);
  useEffect(() => {
    setManifest(null);
    const controller = new AbortController();
    (async () => {
      while (!controller.signal.aborted && session.token()) {
        try {
          await readStream(`/api/runs/${encodeURIComponent(runId)}/stream`, controller.signal, (type, data) => {
            if (type === "manifest") setManifest(JSON.parse(data) as Manifest);
          });
        } catch {
          if (controller.signal.aborted) return;
        }
        await new Promise((r) => setTimeout(r, RECONNECT_MS));
      }
    })();
    return () => controller.abort();
  }, [runId]);
  return manifest;
}
