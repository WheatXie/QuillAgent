import { useState } from "react";
import {
  ArrowUpRight,
  BookOpenText,
  CodeXml,
  Download,
  Square,
  SlidersHorizontal,
} from "lucide-react";
import { Button } from "@/components/arc/button/button";
import { CopyButton } from "@/components/arc/copy-button/copy-button";
import { example, matchesExample, stateNames, type Experiment } from "./model";
import { comparisonIssue, figure, differenceUnit } from "./figures";
import { StateLabel } from "./StateLabel";
import { downloadReport } from "./portable";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import styles from "./ExperimentDesk.module.css";

interface Props {
  record: Experiment;
  ready: boolean;
  full: boolean;
  pending: string;
  onAction: (name: "approve" | "cancel" | "repeat" | "delete") => void;
  onEdit?: () => void;
  onJump?: () => void;
}

function downloadJson(record: Experiment) {
  const data = new Blob([JSON.stringify(record, null, 2) + "\n"], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(data);
  link.download = "experiment-" + record.id + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function Exact({ label, value, unit }: { label: string; value: string; unit?: string }) {
  return (
    <div className={styles.exact}>
      <dt>{label}</dt>
      <dd>
        <span>
          <code>{value}</code>
          {unit && <span className={styles.unit}>{unit}</span>}
        </span>
        <CopyButton variant="plain" iconOnly value={value} label={"复制" + label} />
      </dd>
    </div>
  );
}

function Comparison({ record, issue }: { record: Experiment; issue: string }) {
  const {
    result,
    state,
    snapshot: { plan },
  } = record;
  if (!result) return null;
  const unit = differenceUnit(plan.unit);
  const values = [
    { label: "对照值", ...figure(plan.expected, plan.unit) },
    { label: "实测值", ...figure(result.measured, plan.unit) },
    { label: "差值（实测 − 对照）", ...figure(result.difference, unit, true) },
  ];
  const measured = typeof result.measured === "number" && typeof result.difference === "number";
  const raw = measured || result.stdout || result.stderr || result.image_id || result.backend;
  return (
    <section aria-label="运行结果" className={styles.output} data-state={state}>
      {measured && !issue && (state === "passed" || state === "mismatch") ? (
        <>
          <dl className={styles.metrics}>
            {values.map(({ label, raw, number, unit, rounded }) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>
                  <strong title={raw}>
                    {rounded && <small aria-label="约">≈</small>}
                    {number}
                  </strong>
                  {unit && <span className={styles.unit}>{unit}</span>}
                </dd>
              </div>
            ))}
          </dl>
          <div className={styles.rule}>
            <strong>{result.reason}</strong>
            <span>
              允许绝对误差 ≤ {plan.tolerance} {unit}
            </span>
          </div>
        </>
      ) : (
        !issue && <p className={styles.reason}>{result.reason}</p>
      )}
      {result.error && <p className={styles.notice}>{result.error}</p>}
      {result.truncated && !issue && <p className={styles.notice}>输出已截断，无法用于判定。</p>}
      <div className={styles.line}>
        {raw && (
          <details className={styles.raw} open={state === "invalid" || state === "failed"}>
            <summary>{measured ? "查看原始值、输出与环境" : "查看输出与环境"}</summary>
            {issue && <p className={styles.hint}>原记录说明 · {result.reason}</p>}
            {measured && (
              <dl>
                {values.map(({ label, raw, unit }) => (
                  <Exact key={label} label={label} value={raw} unit={unit} />
                ))}
              </dl>
            )}
            {result.stdout && (
              <>
                <h4>标准输出</h4>
                <pre>{result.stdout}</pre>
              </>
            )}
            {result.stderr && (
              <>
                <h4>标准错误</h4>
                <pre>{result.stderr}</pre>
              </>
            )}
            {(result.image_id || result.backend) && (
              <p className={styles.hint}>
                {[result.backend, result.image_id].filter(Boolean).join(" · ")}
              </p>
            )}
          </details>
        )}
        {(typeof result.duration_ms === "number" || typeof result.exit_code === "number") && (
          <span className={styles.runtime}>
            {[
              typeof result.duration_ms === "number" ? result.duration_ms + " 毫秒" : "",
              typeof result.exit_code === "number" ? "退出码 " + result.exit_code : "",
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        )}
      </div>
    </section>
  );
}

function Method({ record }: { record: Experiment }) {
  const { plan, image, timeout_seconds: seconds } = record.snapshot;
  return (
    <div className={styles.stack}>
      <h3>
        <SlidersHorizontal size={16} />
        判据与参数
      </h3>
      <p>
        将 <code>{plan.metric}</code> 与对照值{" "}
        {plan.expected === null ? "（缺失）" : plan.expected + plan.unit} 比较，绝对差不超过{" "}
        {plan.tolerance} {differenceUnit(plan.unit)} 时通过。随机种子为 {plan.seed}。
      </p>
      {plan.missing && !record.result?.reason?.includes(plan.missing) && (
        <p>待补材料 · {plan.missing}</p>
      )}
      <div className={styles.inputs}>
        <div>
          <h4>输入数据</h4>
          <pre>{plan.input_json || "未提供"}</pre>
        </div>
        <div>
          <h4>参数</h4>
          <pre>{plan.params_json}</pre>
        </div>
      </div>
      <h3>
        <CodeXml size={16} />
        Python 代码
      </h3>
      <pre>{plan.code || "未提供"}</pre>
      <p className={styles.hint}>
        离线容器 · {image} · 限时 {seconds} 秒 · 无网络、无挂载、不可安装依赖
      </p>
    </div>
  );
}

export function Report({ record, ready, full, pending, onAction, onJump, onEdit }: Props) {
  const [accepted, setAccepted] = useState(false);
  const [removing, setRemoving] = useState(false);
  const { state, snapshot, stale } = record;
  const { source, plan } = snapshot;
  const running = state === "running";
  const review = state === "review";
  const busy = !!pending;
  const issue = comparisonIssue(record);
  return (
    <div className={styles.panel}>
      <div className={styles.scroll} role="region" aria-label="实验详情" tabIndex={0}>
        <div className={styles.stack}>
          <div className={styles.line}>
            <div className={styles.identity} role="status">
              {stale && <span className={styles.notice}>历史记录</span>}
              {issue ? (
                <strong className={styles.notice}>无法复核</strong>
              ) : (
                <StateLabel state={state} />
              )}
              <span>{plan.scope === "recalculate" ? "指标复算" : "小样本验证"}</span>
            </div>
            <div className={styles.downloads}>
              <Tooltip content="离线 HTML 包含原文摘录、实验数据、代码与日志。" side="bottom">
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label="下载离线 HTML"
                  onClick={() => downloadReport(record)}
                >
                  <Download size={15} />
                  离线 HTML
                </Button>
              </Tooltip>
              <Button
                variant="ghost"
                size="sm"
                aria-label="下载原始 JSON"
                onClick={() => downloadJson(record)}
              >
                <Download size={15} />
                原始 JSON
              </Button>
            </div>
          </div>
          <p className={styles.claim}>{plan.claim}</p>
          {stale && (
            <p className={styles.notice} role="alert">
              原文版本已变化或无法核实。这份记录仍可查看和下载，重跑前请重新选择依据。
            </p>
          )}
          {plan.claim === example.claim && !matchesExample(source.quote) && (
            <p className={styles.notice}>
              当前选文未包含示例的两项测量值。结果只演示公开示例的计算方法。
            </p>
          )}
          {issue && (
            <p className={styles.notice}>
              原记录为「{stateNames[state]}」。{issue}，无法复核这一结论。
            </p>
          )}
          {state === "missing" && !record.result?.reason && (
            <p>材料不齐，本次未运行。请补充后再审阅。</p>
          )}
          <Comparison record={record} issue={issue} />
          {!review && <p className={styles.hint}>{snapshot.limit_note}</p>}
          <div className={styles.line + " " + styles.divider}>
            <h3>
              <BookOpenText size={16} />
              原文依据{" "}
              <small>
                第 {source.revision} 版 · {source.location}
              </small>
            </h3>
            {onJump && !stale && (
              <Button variant="ghost" size="sm" onClick={onJump}>
                查看原文
                <ArrowUpRight size={15} />
              </Button>
            )}
          </div>
          <div className={styles.evidence}>
            <p className={styles.hint}>
              {source.file_name}
              {source.section ? " / " + source.section : ""}
            </p>
            <blockquote>{source.quote}</blockquote>
          </div>
          {review || state === "missing" ? (
            <Method record={record} />
          ) : (
            <details className={styles.details}>
              <summary>判据、输入数据与代码</summary>
              <Method record={record} />
            </details>
          )}
          <details className={styles.details}>
            <summary>方案来源与指纹</summary>
            <p className={styles.hint}>
              {snapshot.model ? "起草模型 · " + snapshot.model : "手工方案"} ·{" "}
              {new Date(record.created_at).toLocaleString()}
            </p>
            {record.approved_at && (
              <p className={styles.hint}>
                批准时间 · {new Date(record.approved_at).toLocaleString()}
              </p>
            )}
            <dl>
              <Exact label="方案指纹" value={record.fingerprint} />
              <Exact label="原文指纹" value={source.file_hash} />
            </dl>
          </details>
          {review && <p className={styles.hint}>{snapshot.limit_note}</p>}
        </div>
      </div>
      <footer className={styles.footer}>
        {running ? (
          <>
            <p role="status" className={styles.hint}>
              正在离线运行。关闭窗口后可在实验记录中查看结果。
            </p>
            <Button
              size="sm"
              variant="secondary"
              disabled={busy}
              loading={pending === "cancel"}
              onClick={() => onAction("cancel")}
            >
              <Square size={14} />
              停止实验
            </Button>
          </>
        ) : removing ? (
          <>
            <span>删除这份记录及其报告？</span>
            <Button
              size="sm"
              variant="secondary"
              disabled={busy}
              autoFocus
              onClick={() => setRemoving(false)}
            >
              保留
            </Button>
            <Button size="sm" variant="danger" disabled={busy} onClick={() => onAction("delete")}>
              确认删除
            </Button>
          </>
        ) : (
          <>
            {review && !stale && (
              <label className={styles.confirm}>
                <input
                  type="checkbox"
                  checked={accepted}
                  disabled={busy}
                  onChange={(event) => setAccepted(event.currentTarget.checked)}
                />
                我已核对原文、代码、数据和判据，同意在离线容器中运行本次方案
              </label>
            )}
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => setRemoving(true)}>
              删除记录
            </Button>
            {onEdit && (
              <Button size="sm" variant="secondary" disabled={busy || full} onClick={onEdit}>
                {stale ? "重选依据" : state === "missing" ? "补充材料" : "修改方案"}
              </Button>
            )}
            {!stale && review && (
              <Button
                size="sm"
                disabled={busy || !ready || !accepted}
                loading={pending === "approve"}
                onClick={() => onAction("approve")}
              >
                批准并运行
              </Button>
            )}
            {!stale && !review && state !== "missing" && (
              <Button
                size="sm"
                disabled={busy || full}
                loading={pending === "repeat"}
                onClick={() => onAction("repeat")}
              >
                重新审阅并重跑
              </Button>
            )}
          </>
        )}
      </footer>
    </div>
  );
}
