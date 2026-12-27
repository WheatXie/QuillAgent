import { createContext } from "react";
import type { FileNode } from "@/api";
import type { RefTarget, RefChip } from "./refs";

interface SourceScope {
  files: readonly FileNode[];
  jump: (target: RefTarget) => void;
}

export const JumpToSource = createContext<SourceScope | null>(null);
export const AnswerSources = createContext<readonly RefChip[]>([]);
