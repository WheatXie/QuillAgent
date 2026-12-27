import { useState } from "react";
import { Download, Square } from "lucide-react";
import { Button } from "@/components/arc/button/button";
import { example, matchesExample, stateNames } from "./model";
import type { Experiment } from "./model";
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

function download(record: Experiment) {
  const data = new Blob([JSON.stringify(record, null, 2) + "\n"], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(data);
  link.download = "experiment-" + record.id + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function Comparison({ record }: { record: Experiment }) {
  const {
    result,
    state,
    snapshot: { plan },
  } = record;
  if (!result) return null;
  const unit = plan.unit ? " " + plan.unit : "";
  return (
    <section className={styles.output} data-match={state === "passed"} aria-live="polite">
      <h3>{result.reason}</h3>
      {result.measured !== null && result.difference !== null && (
        <div className={styles.grid}>
          <div>
            对照值
            <strong>
              {plan.expected}
              {unit}
            </strong>
          </div>
          <div>
            实测值
            <strong>
              {result.measured}
              {unit}
            </strong>
          </div>
          <div>
            差值（实测 − 对照）
            <strong>
              {result.difference > 0 ? "+" : ""}
              {result.difference}
              {plan.unit === "%" ? " 个百分点" : unit}
            </strong>
          </div>
        </div>
      )}
      {result.duration_ms !== null && (
        <p>
          {result.duration_ms} 毫秒
          {result.exit_code !== null ? " · 退出码 " + result.exit_code : ""}
        </p>
      )}
      {result.error && <p>{result.error}</p>}
      {result.truncated && <p>输出已截断，无法用于判定。</p>}
      {(result.stdout || result.stderr || result.image_id) && (
        <details open={state === "invalid" || state === "failed"}>
          <summary>查看原始输出与环境</summary>
          {result.stdout && <pre>{result.stdout}</pre>}
          {result.stderr && (
            <>
              <p>标准错误</p>
              <pre>{result.stderr}</pre>
            </>
          )}
          {result.image_id && (
            <p>
              {result.backend} · {result.image_id}
            </p>
          )}
        </details>
      )}
    </section>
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

  return (
    <div className={styles.stack}>
      <div className={styles.line}>
        <h3>
          {stateNames[state]} · {plan.scope === "recalculate" ? "指标复算" : "小样本验证"}
        </h3>
        <Button variant="secondary" size="sm" onClick={() => download(record)}>
          <Download size={15} />
          下载报告
        </Button>
      </div>
      <p className={styles.claim}>{plan.claim}</p>
      {stale && (
        <p className={styles.notice} role="alert">
          原文版本已变化或无法核实。保留本次记录，请重新选择依据后再运行。
        </p>
      )}
      {plan.claim === example.claim && !matchesExample(source.quote) && (
        <p className={styles.notice}>
          当前选文未包含示例的两项测量值。结果只演示公开示例的计算方法。
        </p>
      )}
      {running && (
        <div className={styles.line} role="status">
          <p>正在离线运行。关闭此窗口后可在实验记录中查看结果。</p>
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
        </div>
      )}
      <Comparison record={record} />
      <p className={styles.hint}>{snapshot.limit_note}</p>
      <div className={styles.line}>
        <h3>
          依据 · 版本 {source.revision} · {source.location}
        </h3>
        {onJump && (
          <Button variant="ghost" size="sm" onClick={onJump}>
            查看原文
          </Button>
        )}
      </div>
      <p className={styles.hint}>
        {source.file_name}
        {source.section ? " / " + source.section : ""}
      </p>
      <blockquote>{source.quote}</blockquote>
      <h3>判据与参数</h3>
      <p>
        实测字段 <code>{plan.metric}</code> 与对照值{" "}
        {plan.expected === null ? "（缺失）" : plan.expected + " " + plan.unit} 的绝对差不超过{" "}
        {plan.tolerance} {plan.unit === "%" ? "个百分点" : plan.unit} 时通过。随机种子为 {plan.seed}
        。
      </p>
      {plan.missing && <p>缺少材料 · {plan.missing}</p>}
      <pre>{plan.params_json}</pre>
      <h3>输入数据</h3>
      <pre>{plan.input_json || "未提供"}</pre>
      <h3>Python 代码</h3>
      <pre>{plan.code || "未提供"}</pre>
      <div className={styles.hint}>
        <p>
          {snapshot.model ? "起草模型 · " + snapshot.model : "手工方案"} ·{" "}
          {new Date(record.created_at).toLocaleString()}
        </p>
        {record.approved_at && <p>批准时间 · {new Date(record.approved_at).toLocaleString()}</p>}
        <p>
          离线容器 · {snapshot.image} · 限时 {snapshot.timeout_seconds} 秒 ·
          无网络、无挂载、不可安装依赖
        </p>
        <p>方案指纹 · {record.fingerprint}</p>
        <p>原文指纹 · {source.file_hash}</p>
      </div>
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
      {!running && (
        <div className={styles.actions}>
          {removing ? (
            <>
              <span>删除这份记录及其报告？</span>
              <Button
                size="sm"
                variant="secondary"
                disabled={busy}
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
                  disabled={busy || !ready || !accepted}
                  loading={pending === "approve"}
                  onClick={() => onAction("approve")}
                >
                  批准并运行
                </Button>
              )}
              {!stale && !review && state !== "missing" && (
                <Button
                  disabled={busy || full}
                  loading={pending === "repeat"}
                  onClick={() => onAction("repeat")}
                >
                  重新审阅并重跑
                </Button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
