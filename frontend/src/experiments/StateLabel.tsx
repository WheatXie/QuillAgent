import {
  CircleCheck,
  CircleAlert,
  ClipboardCheck,
  FileQuestion,
  LoaderCircle,
  OctagonAlert,
  TimerOff,
  CircleStop,
  CircleX,
} from "lucide-react";
import { stateNames, type Summary } from "./model";
import styles from "./ExperimentDesk.module.css";

const icons = {
  review: ClipboardCheck,
  missing: FileQuestion,
  running: LoaderCircle,
  passed: CircleCheck,
  mismatch: CircleAlert,
  invalid: OctagonAlert,
  failed: CircleX,
  timeout: TimerOff,
  cancelled: CircleStop,
  interrupted: CircleStop,
};

export function StateLabel({ state }: Pick<Summary, "state">) {
  const Icon = icons[state];
  return (
    <span className={styles.state} data-state={state}>
      <Icon size={16} aria-hidden />
      {stateNames[state]}
    </span>
  );
}
