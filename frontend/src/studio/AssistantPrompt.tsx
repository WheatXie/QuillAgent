import { useRef, useState } from "react";
import {
  ArrowUpRight,
  Scan,
  TextQuote,
  ListEnd,
  Spline,
  BookOpenText,
  Feather,
  Paintbrush,
  Leaf,
  Sailboat,
  Telescope,
} from "lucide-react";
import { Popup } from "./Tools";
import { artRequest, subjectLimit, type Instruction } from "./assistant";
import type { Kind } from "./protocol";
import s from "./AssistantPrompt.module.css";

const options = {
  illustration: [
    {
      icon: Leaf,
      name: "植物",
      text: "在右上方画一片银杏叶，细细的叶脉从叶柄向外散开，扇形边缘略有起伏。",
    },
    {
      icon: Telescope,
      name: "仪器",
      text: "画一台架在三脚架上的天文望远镜，镜筒朝左上方倾斜，镜片上留一点反光。",
    },
    {
      icon: Sailboat,
      name: "分两处画",
      text: "左上方画一座海边灯塔，塔顶亮着灯。右下方画一艘小帆船，船底留几道水纹。",
    },
  ],
  notes: [
    {
      icon: TextQuote,
      name: "标注重点",
      text: "选出本页两处最值得读的原句，各写一条简短的中文悬停批注，分别用不同颜色。",
    },
    {
      icon: Spline,
      name: "画出关系",
      text: "读懂本页，用一张简洁的流程图画出关键关系，再用带弧线的短边注点明依据。",
    },
  ],
  draft: [
    {
      icon: Feather,
      name: "润色",
      text: "润色选中段落，删掉重复表述，保留事实、数据、引文与术语。",
    },
    {
      icon: ListEnd,
      name: "补过渡段",
      text: "读前后文，在所选段落后补一句自然的衔接，不引入新结论。",
    },
  ],
  reply: [
    {
      icon: BookOpenText,
      name: "解释这里",
      text: "读选中标记和周围原文，作为对这条批注的回复，用一句话解释这里的意思。",
    },
    {
      icon: TextQuote,
      name: "标出依据",
      text: "找出本页最能支持选中批注的一句原文，为它添加一条悬停说明。",
    },
  ],
};
export function QuillSpark() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" fill="none">
      <path
        fill="currentColor"
        d="M14.7 1.3c.25-.69 1.19-.69 1.41 0 1.1 3.44 2.08 4.47 5.5 5.49.7.22.7 1.18 0 1.41-3.46 1.08-4.46 2.04-5.5 5.5-.22.71-1.16.71-1.41 0-1.02-3.5-2-4.44-5.48-5.5-.71-.23-.71-1.19 0-1.41 3.43-1.02 4.45-2.05 5.48-5.49Z"
      />
      <path
        d="M8.3 10.9q-4.5 3.4-6 10.1c5.1-1.1 8.5-2.2 10.3-5.2M2.6 20.7l6.9-6.2M14.9 20.6q3.85-4 6.1-1.9"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="1.9"
      />
    </svg>
  );
}
interface Props {
  kind: Kind | "illustration";
  page: number;
  selected: string | null;
  disabled: boolean;
  launch: (instruction: Instruction) => boolean;
}
export function AssistantPrompt({ kind, page, selected, disabled, launch }: Props) {
  const [open, setOpen] = useState(false);
  const [text, write] = useState("");
  const [image, share] = useState(false);
  const [error, show] = useState("");
  const entry = useRef<HTMLTextAreaElement>(null);
  const notes = kind !== "draft";
  const drawing = kind === "illustration";
  const title = drawing ? "手绘插画" : notes ? "Agent 批注" : "Agent 编辑";
  const choices = kind === "notes" && selected ? options.reply : options[kind];
  function toggle(active: boolean) {
    setOpen(active);
    show("");
    if (!active) share(false);
  }
  function run() {
    if (!text.trim()) return;
    const instruction = drawing ? artRequest(text) : text.trim();
    if (!launch({ instruction, page, selected, vision: notes && image })) {
      show("请先填好当前批注，或把它收起。");
      return;
    }
    toggle(false);
  }
  return (
    <Popup
      label={title}
      trigger={
        <span className={s.trigger} data-drawing={drawing}>
          {drawing ? <Paintbrush /> : <QuillSpark />}
          <span>{drawing ? "手绘" : "Agent"}</span>
        </span>
      }
      disabled={disabled}
      align="end"
      open={open}
      onOpenChange={toggle}
    >
      <form
        className={s.prompt}
        onSubmit={(e) => {
          e.preventDefault();
          run();
        }}
      >
        <header>
          {drawing ? <Paintbrush /> : <QuillSpark />}
          {title}
          <small>
            {notes
              ? "第 " + page + " 页" + (selected ? " · 已选标记" : "")
              : selected
                ? "已选段落"
                : "当前编辑稿"}
          </small>
        </header>
        <textarea
          ref={entry}
          autoFocus
          aria-label={drawing ? "手绘内容和位置" : "给 Agent 的指令"}
          value={text}
          rows={3}
          placeholder={
            drawing
              ? "想画什么？可以一次描述多处。让 Agent 自由配色，或写下想用的颜色。"
              : notes
                ? "希望在哪儿加说明或画图？"
                : "想怎么改这一段或页面版式？"
          }
          maxLength={drawing ? subjectLimit : 2400}
          onChange={(e) => write(e.target.value)}
          onKeyDown={(e) => {
            e.stopPropagation();
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.nativeEvent.isComposing) {
              e.preventDefault();
              run();
            }
            if (e.key === "Escape") toggle(false);
          }}
        />
        <div className={s.choices}>
          {choices.map((o) => (
            <button
              type="button"
              key={o.name}
              onClick={() => {
                write(o.text);
                entry.current?.focus();
              }}
            >
              <o.icon size={14} />
              {o.name}
            </button>
          ))}
        </div>
        {notes && (
          <label>
            <input type="checkbox" checked={image} onChange={(e) => share(e.target.checked)} />
            <Scan size={15} />
            附上原页图像供视觉模型查看
          </label>
        )}
        <p>
          {notes ? "将本页文字和标记发给当前模型。" : "将相关段落和版式发给当前模型。"}
          {drawing
            ? "复杂插画构图可能需要几十秒，随后在本机逐笔演示。"
            : "可用 @名称调用项目指引。"}
        </p>
        {error && <p role="alert">{error}</p>}
        <footer>
          <span>确认后才写入副本</span>
          <button type="submit" disabled={!text.trim()}>
            生成预览 <ArrowUpRight size={15} />
          </button>
        </footer>
      </form>
    </Popup>
  );
}
