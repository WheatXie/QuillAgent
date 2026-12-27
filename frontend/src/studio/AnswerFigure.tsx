import { Component, useState, type CSSProperties, type ReactNode } from "react";
import { createLibrary, defineComponent, Renderer } from "@openuidev/react-lang";
import { motion, useReducedMotion } from "motion/react";
import { List, ChartNoAxesColumn, Route, Columns2 } from "lucide-react";
import { figureData, figureProps, figureSource, type FigureData } from "./figure";
import { inkColor, inkFor } from "./ink";
import styles from "./AnswerFigure.module.css";

function TextRows({ rows }: FigureData) {
  return (
    <dl className={styles.data}>
      {rows.map(([label, value], i) => (
        <div key={i}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function FigureView({ data }: { data: FigureData }) {
  const [plain, setPlain] = useState(false);
  const reduced = useReducedMotion();
  const { kind, title, rows } = data;
  const Icon = kind === "bars" ? ChartNoAxesColumn : kind === "flow" ? Route : Columns2;
  const high =
    kind === "bars"
      ? rows[0][1].endsWith("%")
        ? 100
        : Math.max(1e-10, ...rows.map((row) => parseFloat(row[1])))
      : 1;
  return (
    <figure className={styles.figure} aria-label={title} data-figure={kind}>
      <figcaption>
        <Icon size={16} aria-hidden="true" />
        <span>{title}</span>
        <button
          type="button"
          aria-label={plain ? "查看图示" : "查看文字对照"}
          title={plain ? "查看图示" : "查看文字对照"}
          onClick={() => setPlain(!plain)}
        >
          {plain ? <Icon size={15} /> : <List size={15} />}
        </button>
      </figcaption>
      {plain ? (
        <TextRows {...data} />
      ) : (
        <ol className={styles.rows} data-kind={kind}>
          {rows.map(([label, detail], i) => (
            <motion.li
              key={i}
              initial={reduced ? false : { opacity: 0, y: 4 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.18, delay: i * 0.034 }}
              style={{ "--tone": inkColor(inkFor(i)) } as CSSProperties}
            >
              {kind === "flow" && <span className={styles.node}>{i + 1}</span>}
              <b>{label}</b>
              <span className={styles.value}>{detail}</span>
              {kind === "bars" && (
                <span className={styles.track} aria-hidden>
                  <motion.span
                    style={{ width: (100 * parseFloat(detail)) / high + "%" }}
                    initial={reduced ? false : { scaleX: 0 }}
                    animate={{ scaleX: 1 }}
                    transition={{ type: "spring", stiffness: 200, damping: 29, delay: 0.04 * i }}
                  />
                </span>
              )}
            </motion.li>
          ))}
        </ol>
      )}
    </figure>
  );
}

const library = createLibrary({
  root: "Figure",
  components: [
    defineComponent({
      name: "Figure",
      description: "用短语显示论文流程、方法对照或同单位数据。",
      props: figureProps,
      component: ({ props }) => <FigureView data={props} />,
    }),
  ],
});

class ChartBoundary extends Component<{ data: FigureData; children: ReactNode }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <TextRows {...this.props.data} /> : this.props.children;
  }
}
function OpenFigure({ data }: { data: FigureData }) {
  const [failed, setFailed] = useState(false);
  if (failed) return <TextRows {...data} />;
  return (
    <ChartBoundary data={data}>
      <Renderer
        response={figureSource(data)}
        library={library}
        onError={(errors) => {
          if (errors.length) setFailed(true);
        }}
        publishObservability={false}
      />
    </ChartBoundary>
  );
}

export default function AnswerFigure({ source }: { source: string }) {
  const data = figureData(source);
  if (!data)
    return (
      <details className={styles.problem}>
        <summary>图解格式不完整，查看原始文字</summary>
        <code>{source.slice(0, 2200)}</code>
      </details>
    );
  return <OpenFigure key={source} data={data} />;
}
