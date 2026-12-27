import { createContext } from "react";

export type ResumeTurn = (prompt: string, meta: unknown, id: string) => void;
export const ResumeChat = createContext<ResumeTurn | null>(null);
