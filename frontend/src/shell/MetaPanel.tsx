/** 信息栏面板：文件元信息、目录与文字块的切换、以及文件级操作菜单 */
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import {
  AlignLeft,
  BookOpen,
  Check,
  Cpu,
  Ellipsis,
  Filter,
  HardDrive,
  Layers,
  ListTree,
  Pencil,
  Trash2,
} from "lucide-react";
import { pageMeta, type BlockOut, type BlocksPayload, type FileNode } from "@/api";
import { Badge } from "@/components/arc/badge/badge";
import { Button } from "@/components/arc/button/button";
import { DropdownMenu } from "@/components/arc/dropdown-menu/dropdown-menu";
import { ScrollArea } from "@/components/arc/scroll-area/scroll-area";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import { TYPE_TONE } from "./block-tone";
import { formatSize } from "./model";
import type { OutlineEntry, OutlineRow } from "./outline";
import { engineInfo, STATUS } from "./status";

/** 文字块筛选。四档互斥，用分段控件而不是多选，语义就是「现在看哪一类」 */
type BlockFilter = "all" | "title" | "structure" | "body";

const FILTERS: readonly {
  value: BlockFilter;
  label: string;
  match: (block: BlockOut) => boolean;
}[] = [
  { value: "all", label: "全部", match: () => true },
  { value: "title", label: "标题", match: (block) => block.type === "title" },
  {
    value: "structure",
    label: "公式表格",
    match: (block) => block.type === "formula" || block.type === "table",
  },
  {
    value: "body",
    label: "正文",
    match: (block) => block.type === "text" || block.type === "list",
  },
];

/** 一次列多少条。留着上限是因为列表本身不虚拟化，一次铺几百条会拖慢滚动 */
const PAGE_SIZE = 200;

/** 页签提示带上该页尺寸：每页尺寸可能不同，只能按页码去 pages 里查 */
/** 表格块在列表里只报形状：整段 HTML 源码在两百字宽的行里读不出任何信息 */
function tableSummary(block: BlockOut): string {
  const rows = block.cells?.length ?? 0;
  const cols = block.cells?.[0]?.length ?? 0;
  if (rows > 0 && cols > 0) return `表格 · ${cols} 列 × ${rows} 行`;
  const count = block.cells?.reduce((sum, row) => sum + row.length, 0) ?? 0;
  return count > 0 ? `表格 · 共 ${count} 个单元格` : "表格";
}

/**
 * 公式块压成一行 LaTeX 摘要。不引 KaTeX：这一栏只为认出是哪条式子，
 * 为它加三百多 KB 的渲染依赖不值，去掉空格后的原文本身已经够读。
 */
function formulaSummary(block: BlockOut): string {
  const source = (block.markup || block.text).replace(/\s+/g, "");
  return source.length > 0 ? source : "公式";
}

function pageHint(doc: BlocksPayload, page: number): string {
  const meta = pageMeta(doc, page);
  if (!meta) return `第 ${page} 页`;
  const width = Math.round(meta.width);
  const height = Math.round(meta.height);
  return `第 ${page} 页 · ${width}×${height}pt`;
}

export interface MetaPanelProps {
  reading: FileNode | null;
  blocks: BlocksPayload | null;
  /** 目录树拍平后的行，带缩进层级 */
  rows: readonly OutlineRow[];
  /** 目录里当前所在章节的 key */
  activeKey: string | null;
  /** 文字块里选中的那一条 */
  pickedId: string | null;
  /** 当前显示目录还是文字块 */
  view: string;
  onViewChange: (value: string) => void;
  onRename: (file: FileNode) => void;
  onRemove: (file: FileNode) => void;
  /** 点目录条目跳到该章节所在位置，书签条目没有坐标时退到页顶 */
  onJumpOutline: (entry: OutlineEntry) => void;
  /** 点文字块跳到它的位置并高亮 */
  onPickBlock: (block: BlockOut) => void;
}

/** 信息栏本体，改名和删除都收在标题栏的菜单里，不再占正面的位置 */
export function MetaPanel({
  reading,
  blocks,
  rows,
  activeKey,
  pickedId,
  view,
  onViewChange,
  onRename,
  onRemove,
  onJumpOutline,
  onPickBlock,
}: MetaPanelProps) {
  const nameRef = useRef<HTMLDivElement>(null);
  const outlineRef = useRef<HTMLOListElement>(null);
  // 筛选栏只在文字块视图里存在，用回调 ref 拿节点，切视图才会重新接上观察器
  const [filterNode, setFilterNode] = useState<HTMLDivElement | null>(null);
  const [filter, setFilter] = useState<BlockFilter>("all");
  // 四档筛选在 228px 的最窄面板里塞不下（实测轨道要 247px），窄了换成下拉，别让选项被裁掉
  const [narrow, setNarrow] = useState(false);

  // 读到第 28 页时选中行可能落在列表视口外，看不见就不知道自己读到哪。
  // 用 nearest 而不是 center：只在真的看不见时挪最小的一段，别跟用户翻目录的动作抢
  useEffect(() => {
    if (!activeKey) return;
    const row = outlineRef.current?.querySelector('[data-active="true"]');
    row?.scrollIntoView({ block: "nearest" });
  }, [activeKey]);

  useEffect(() => {
    if (!filterNode) return;
    const observer = new ResizeObserver(() => setNarrow(filterNode.clientWidth < 250));
    observer.observe(filterNode);
    return () => observer.disconnect();
  }, [filterNode]);

  // reading_order 是合并后重算的顺序，source_order 只是解析器给的原始顺序，列表一律按前者排
  const ordered = useMemo<BlockOut[]>(
    () => (blocks ? [...blocks.blocks].sort((a, b) => a.reading_order - b.reading_order) : []),
    [blocks],
  );

  const filtered = useMemo(() => {
    const match = FILTERS.find((item) => item.value === filter)?.match ?? (() => true);
    return ordered.filter(match);
  }, [ordered, filter]);

  // 换文件、换筛选都要回到第一屏。拿 key 比对而不是用 effect 重置，少一次多画的中间态
  const listKey = `${blocks?.file_id ?? ""}:${blocks?.parse_revision ?? 0}:${filter}`;
  const [shown, setShown] = useState({ key: listKey, limit: PAGE_SIZE });
  const limit = shown.key === listKey ? shown.limit : PAGE_SIZE;

  const engine = blocks ? engineInfo(blocks.engine) : null;

  /** 名字放不下时可以直接按住左右拖，触控板横向滑也行 */
  function panName(event: ReactPointerEvent<HTMLDivElement>) {
    const element = nameRef.current;
    if (!element || element.scrollWidth <= element.clientWidth) return;
    const startX = event.clientX;
    const startLeft = element.scrollLeft;
    element.setPointerCapture(event.pointerId);
    element.dataset.panning = "true";

    const move = (moveEvent: PointerEvent) => {
      element.scrollLeft = startLeft - (moveEvent.clientX - startX);
    };
    const stop = () => {
      element.removeEventListener("pointermove", move);
      element.removeEventListener("pointerup", stop);
      element.removeEventListener("pointercancel", stop);
      delete element.dataset.panning;
    };
    element.addEventListener("pointermove", move);
    element.addEventListener("pointerup", stop);
    element.addEventListener("pointercancel", stop);
  }

  return (
    <aside className="card" aria-label="文献信息">
      <header className="cardHead">
        <span className="cardTitle">文献信息</span>
        {reading && (
          <div className="metaSwitch" role="group" aria-label="文献信息视图">
            <Tooltip content="目录">
              <button
                type="button"
                className="metaSwitchButton"
                aria-pressed={view === "outline"}
                aria-label="目录"
                onClick={() => onViewChange("outline")}
              >
                <ListTree size={15} strokeWidth={1.8} />
              </button>
            </Tooltip>
            <Tooltip content="文字块">
              <button
                type="button"
                className="metaSwitchButton"
                aria-pressed={view === "blocks"}
                aria-label="文字块"
                onClick={() => onViewChange("blocks")}
              >
                <AlignLeft size={15} strokeWidth={1.8} />
              </button>
            </Tooltip>
          </div>
        )}
        {reading && (
          <DropdownMenu
            appearance="icon"
            label="当前文献操作"
            icon={<Ellipsis size={15} strokeWidth={1.9} />}
            items={[
              { label: "改名", icon: <Pencil size={14} />, onSelect: () => onRename(reading) },
              {
                label: "删除",
                icon: <Trash2 size={14} />,
                destructive: true,
                separatorBefore: true,
                onSelect: () => onRemove(reading),
              },
            ]}
          />
        )}
      </header>

      {reading ? (
        <>
          <div className="metaHead">
            <div className="metaNameRow">
              <div className="metaName" ref={nameRef} title={reading.name} onPointerDown={panName}>
                {reading.name}
              </div>
              <Badge size="sm" tone={STATUS[reading.status].tone} dot>
                {STATUS[reading.status].label}
              </Badge>
            </div>
            <div className="metaFacts">
              <span className="metaFact" title="文件大小">
                <HardDrive
                  className="metaFactIcon"
                  size={13}
                  strokeWidth={1.7}
                  aria-hidden="true"
                />
                <span className="metaFactValue">{formatSize(reading.size_bytes)}</span>
              </span>
              {blocks && (
                <span className="metaFact" title="页数">
                  <BookOpen
                    className="metaFactIcon"
                    size={13}
                    strokeWidth={1.7}
                    aria-hidden="true"
                  />
                  <span className="metaFactValue">{blocks.page_count} 页</span>
                </span>
              )}
              {rows.length > 0 && (
                <span className="metaFact" title="目录条目">
                  <ListTree
                    className="metaFactIcon"
                    size={13}
                    strokeWidth={1.7}
                    aria-hidden="true"
                  />
                  <span className="metaFactValue">{rows.length} 章</span>
                </span>
              )}
              {blocks && (
                <span className="metaFact" title="文字块">
                  <Layers className="metaFactIcon" size={13} strokeWidth={1.7} aria-hidden="true" />
                  <span className="metaFactValue">{blocks.blocks.length} 块</span>
                </span>
              )}
              {engine && (
                <span className="metaFact" title="解析器">
                  <Cpu className="metaFactIcon" size={13} strokeWidth={1.7} aria-hidden="true" />
                  <span className="metaFactValue">{engine.label}</span>
                </span>
              )}
            </div>
            {/* 混合产物两路各管一段，光写「混合」看不出谁做了什么，这句话得能读到而不是只在 tooltip 里 */}
            {engine && <p className="metaNote">{engine.hint}</p>}
          </div>

          {view === "outline" ? (
            <ScrollArea
              className="cardBody cardBodyTight metaList"
              label="文献信息分区内容"
              fade={20}
            >
              {rows.length > 0 ? (
                <ol className="outlineList" ref={outlineRef}>
                  {rows.map(({ entry, depth }) => (
                    <li key={entry.key}>
                      <button
                        type="button"
                        className="outlineRow"
                        data-active={entry.key === activeKey}
                        aria-current={entry.key === activeKey ? "true" : undefined}
                        style={{ paddingLeft: 8 + depth * 12 }}
                        title={`跳到第 ${entry.page} 页`}
                        onClick={() => onJumpOutline(entry)}
                      >
                        <span className="outlineTitle">{entry.title}</span>
                        <span className="outlinePage">{entry.page}</span>
                      </button>
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="placeholderNote">
                  这篇 PDF 没有书签，解析产物里也没找到标题块，暂时只剩文字块视图能看。
                </p>
              )}
            </ScrollArea>
          ) : blocks ? (
            <>
              <div className="blockFilter" ref={setFilterNode}>
                {narrow ? (
                  // 窄档用下拉：一次只看当前档位，点开才列四档，省下横向空间
                  <DropdownMenu
                    appearance="ghost"
                    label={FILTERS.find((item) => item.value === filter)?.label ?? "全部"}
                    icon={<Filter size={14} strokeWidth={1.8} />}
                    items={FILTERS.map((item) => ({
                      label: item.label,
                      icon: item.value === filter ? <Check size={14} /> : undefined,
                      onSelect: () => setFilter(item.value),
                    }))}
                  />
                ) : (
                  <SegmentedControl
                    label="文字块筛选"
                    options={FILTERS.map(({ value, label }) => ({ value, label }))}
                    value={filter}
                    onValueChange={(next) => setFilter(next as BlockFilter)}
                  />
                )}
              </div>
              <ScrollArea
                className="cardBody cardBodyTight metaList"
                label="文献信息分区内容"
                fade={20}
              >
                <div className="blockList">
                  {filtered.slice(0, limit).map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className="blockRow"
                      data-selected={item.id === pickedId}
                      aria-pressed={item.id === pickedId}
                      onClick={() => onPickBlock(item)}
                    >
                      <div className="blockMeta">
                        <span className="blockPage" title={pageHint(blocks, item.page)}>
                          p{item.page}
                        </span>
                        {/* 类型用共享 tone 家族上色，扫一眼就能分出正文、标题、图表 */}
                        <span className="blockType" data-tone={TYPE_TONE[item.type]}>
                          {item.type}
                        </span>
                      </div>
                      {item.type === "table" ? (
                        <span className="blockSummary blockSummaryMono">{tableSummary(item)}</span>
                      ) : item.type === "formula" ? (
                        <span
                          className="blockSummary blockSummaryMono"
                          title={item.markup || item.text}
                        >
                          {formulaSummary(item)}
                        </span>
                      ) : (
                        <span className="blockText">{item.text || `(${item.type})`}</span>
                      )}
                      {/* 章节路径从一级排到当前节，压成一行展示，层级信息留给 tooltip */}
                      {item.section_path.length > 0 && (
                        <span className="blockSection" title={item.section_path.join(" / ")}>
                          {item.section_path.join(" / ")}
                        </span>
                      )}
                    </button>
                  ))}
                </div>
                {filtered.length > limit && (
                  <div className="blockMore">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => setShown({ key: listKey, limit: limit + PAGE_SIZE })}
                    >
                      显示更多（还剩 {filtered.length - limit} 条）
                    </Button>
                  </div>
                )}
                {filtered.length === 0 && (
                  <p className="placeholderNote">这一类没有块，换个筛选看看。</p>
                )}
              </ScrollArea>
            </>
          ) : (
            <div className="cardBody cardBodyCentered">
              <p className="placeholderNote">解析完成后这里列出文字块和坐标。</p>
            </div>
          )}
        </>
      ) : (
        <div className="cardBody cardBodyCentered">
          <p className="placeholderNote">选一篇论文后，这里显示它的大小、页数与目录。</p>
        </div>
      )}
    </aside>
  );
}
