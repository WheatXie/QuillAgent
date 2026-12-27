import { createContext } from "react";
import type { RefTarget, RefChip } from "./refs";

export const JumpToSource = createContext<((target: RefTarget) => void) | undefined>(undefined);
export const AnswerSources = createContext<readonly RefChip[]>([]);
