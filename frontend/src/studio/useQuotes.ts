import { useEffect, useState } from "react";
import { send } from "@/api";
import type { Mode, Notes } from "./protocol";

export function useQuotes(id: string, mode: Mode, notes: Notes | undefined, refreshKey = 0) {
  const [data, setData] = useState<Notes | null>(null);
  useEffect(() => {
    if (mode !== "read" || (notes && refreshKey === 0)) return;
    const controller = new AbortController();
    void send<Notes>(
      "GET",
      "/api/files/" + encodeURIComponent(id) + "/studio/annotations",
      undefined,
      controller.signal,
    )
      .then((all) => {
        if (!controller.signal.aborted) setData(all);
      })
      .catch(() => {
        if (!controller.signal.aborted) setData(null);
      });
    return () => controller.abort();
  }, [mode, notes, id, refreshKey]);
  return (notes ?? data)?.items.filter((m) => !!m.regions?.length && !!m.text) ?? [];
}
