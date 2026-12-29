/** 模型 id 到品牌图标的映射：认不出的用首字母方块，mark 缓存起来不在渲染里新建组件 */
import { createElement } from "react";
import type { ComponentType } from "react";
import { Bot, Info } from "lucide-react";
import Claude from "@lobehub/icons/es/Claude";
import DeepSeek from "@lobehub/icons/es/DeepSeek";
import Gemini from "@lobehub/icons/es/Gemini";
import Hunyuan from "@lobehub/icons/es/Hunyuan";
import Minimax from "@lobehub/icons/es/Minimax";
import Mistral from "@lobehub/icons/es/Mistral";
import Moonshot from "@lobehub/icons/es/Moonshot";
import OpenAI from "@lobehub/icons/es/OpenAI";
import Qwen from "@lobehub/icons/es/Qwen";
import Stepfun from "@lobehub/icons/es/Stepfun";
import XiaomiMiMo from "@lobehub/icons/es/XiaomiMiMo";
import Zhipu from "@lobehub/icons/es/Zhipu";
import type { ChatMark, ChatModel } from "@/components/arc/ai-chat/ai-chat";

interface Brand {
  label: string;
  match: RegExp;
  Icon: ComponentType<{ className?: string; size?: number | string }>;
}

/** 上游模型 id 的前缀对到品牌。反代自起的名字对不上就退回首字母 */
const BRANDS: Brand[] = [
  {
    label: "OpenAI",
    match: /^(?:openai\/)?(?:gpt(?:\d+o?)?|o\d+)(?=[-_.:]|$)/i,
    Icon: OpenAI,
  },
  { label: "Google", match: /^(?:google\/)?gemini(?=\d|[-_.:]|$)/i, Icon: Gemini },
  { label: "Anthropic", match: /^(?:anthropic\/)?claude(?=\d|[-_.:]|$)/i, Icon: Claude },
  { label: "通义千问", match: /^(?:qwen\/)?qwen(?=\d|[-_.:]|$)/i, Icon: Qwen },
  {
    label: "Mistral",
    match: /^(?:mistralai\/)?(?:mistral|mixtral)(?=\d|[-_.:]|$)/i,
    Icon: Mistral,
  },
  { label: "DeepSeek", match: /^deepseek/i, Icon: DeepSeek },
  { label: "智谱", match: /^(glm|chatglm)/i, Icon: Zhipu },
  { label: "腾讯混元", match: /^(hy|hunyuan)(?=\d|[-_.:]|$)/i, Icon: Hunyuan },
  { label: "月之暗面", match: /^kimi/i, Icon: Moonshot },
  { label: "MiniMax", match: /^minimax/i, Icon: Minimax },
  { label: "小米", match: /^mimo/i, Icon: XiaomiMiMo },
  { label: "阶跃星辰", match: /^step/i, Icon: Stepfun },
];

// 仅展示时去掉 WorkBuddy 的命名空间，保留模型自身的版本标签。
function markKey(id: string): string {
  return id.replace(/^cn:/i, "");
}

function brandOf(id: string): Brand | null {
  return BRANDS.find((brand) => brand.match.test(id)) ?? null;
}

/** 品牌图标包成 ai-chat 认的形状：继承 currentColor，尺寸交给外层 */
function brandMark(Icon: Brand["Icon"]): ChatMark {
  const Mark = ({ className }: { className?: string }) =>
    createElement(Icon, { className, size: "1em" });
  Mark.displayName = "BrandMark";
  return Mark;
}

/** 首字母最多两位，去掉分隔符 */
function initials(id: string): string {
  const cleaned = id.replace(/[^0-9a-zA-Z\u4e00-\u9fa5]+/g, "");
  return (cleaned.slice(0, 2) || "?").toUpperCase();
}

function initialMark(id: string): ChatMark {
  const text = initials(id);
  const Mark = ({ className }: { className?: string }) =>
    createElement(
      "svg",
      { className, viewBox: "0 0 24 24", "aria-hidden": true },
      createElement("rect", {
        x: 1,
        y: 1,
        width: 22,
        height: 22,
        rx: 6,
        fill: "currentColor",
        opacity: 0.14,
      }),
      createElement(
        "text",
        {
          x: 12,
          y: 16.4,
          textAnchor: "middle",
          fontSize: 10,
          fontWeight: 500,
          fill: "currentColor",
        },
        text,
      ),
    );
  Mark.displayName = "InitialMark";
  return Mark;
}

function iconMark(Icon: typeof Info, displayName: string): ChatMark {
  const Mark = ({ className }: { className?: string }) =>
    createElement(Icon, {
      className,
      size: "1em",
      strokeWidth: 1.75,
      "aria-hidden": true,
    });
  Mark.displayName = displayName;
  return Mark;
}

const UNRECORDED_MODEL_MARK = iconMark(Bot, "UnrecordedModelMark");
const LOCAL_NOTICE_MARK = iconMark(Info, "LocalNoticeMark");

// 同一个 id 的 mark 只建一次：组件身份稳定，聊天记录重渲染时不会整段重挂
const marks = new Map<string, ChatMark>();

/** 一个 id 的图标组件，缓存命中就复用 */
export function markFor(id: string): ChatMark {
  const key = markKey(id).trim();
  if (!key) return UNRECORDED_MODEL_MARK;
  const cached = marks.get(key);
  if (cached) return cached;
  const brand = brandOf(key);
  const mark = brand ? brandMark(brand.Icon) : initialMark(key);
  marks.set(key, mark);
  return mark;
}

/** 供应商名，设置里按它分组 */
export function providerLabel(id: string): string {
  return brandOf(markKey(id))?.label ?? "其他";
}

const UNRECORDED_MODEL_NAME = "未记录模型";
const LOCAL_NOTICE_NAME = "本地提示";

/** 一个模型 id 变成 ai-chat 的 ChatModel：名字就用 id，标注写供应商 */
export function toChatModel(id: string): ChatModel {
  if (!id.trim()) return { id: "", name: UNRECORDED_MODEL_NAME, mark: UNRECORDED_MODEL_MARK };
  const brand = brandOf(markKey(id));
  return { id, name: id, note: brand?.label, mark: markFor(id) };
}

/** 仅用于单条回复展示：无真实模型 id 且显式为 local 时归因本地提示，保留原始 id */
export function displayReplyModel(model: ChatModel, responseOrigin?: string | null): ChatModel {
  if (model.id.trim()) return model;
  if (responseOrigin === "local") {
    return { ...model, name: LOCAL_NOTICE_NAME, mark: LOCAL_NOTICE_MARK };
  }
  if (model.name === UNRECORDED_MODEL_NAME && model.mark === UNRECORDED_MODEL_MARK) {
    return model;
  }
  return { ...model, name: UNRECORDED_MODEL_NAME, mark: UNRECORDED_MODEL_MARK };
}

export function toChatModels(ids: string[]): ChatModel[] {
  return ids.map(toChatModel);
}
