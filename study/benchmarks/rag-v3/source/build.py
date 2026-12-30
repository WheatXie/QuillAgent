"""Generate the self-contained Chinese study report from archived scores."""
import json
import math
import re
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def read(path):
    return (ROOT / path).read_text(encoding='utf-8')


def data(path):
    return json.loads(read(path + '.json'))


def link(url, text):
    return f'<a href="{escape(url)}">{escape(text)}</a>'


def table(caption, headings, rows):
    head = ''.join(f'<th scope="col">{v}</th>' for v in headings)
    lines = ''.join('<tr><th scope="row">' + str(row[0]) + '</th>' +
                    ''.join(f'<td>{v}</td>' for v in row[1:]) + '</tr>' for row in rows)
    return (f'<div class="scroll" role="region" tabindex="0" aria-label="{caption}">'
            f'<table><caption>{caption}</caption><thead><tr>{head}</tr></thead>'
            f'<tbody>{lines}</tbody></table></div>')


o = data('official/result')
t = data('transfer/result')
c = data('crop/result')
p = o['paired']
systems = o['systems']
names = dict(bm25='BM25', dense='E5', equal_rrf='等权 RRF', rrf='加权 RRF', convex='分数融合')
metrics = 'ndcg_cut_10 P_5 P_10 mrr_10 map_cut_10 recall_10 recall_40 hit_10 complete_10'.split()
baseline, candidate = (systems[k][metrics[0]] for k in ('rrf', 'convex'))
assert not p['better'] and o['weight'] == t['weight'] == .5
ranks = data('../../../eval/baselines/rag-scifact')['rows']
assert ranks['275'][-1] == [30, 7, 1]
assert ranks['1272'] == [['17081238'], [4], [40], [5], [7], [23]]
chapters = []


def section(key, title, body):
    chapters.append((key, title, body))


def intervals():
    # Shared axis from -0.01 to +0.04.
    rows = ''
    for caption, key in [('按题抽样', 'query_ci'), ('按共享论文分组抽样', 'cluster_ci')]:
        lo, hi = p[key]
        rows += f'''<div class="between"><b>{caption}</b><span>[{lo:.6f}, {hi:.6f}]</span></div>
        <div class="track"><i style="left:{20+2000*lo}%;width:{2000*(hi-lo)}%"></i>
        <em style="left:{20+2000*p['delta']}%"></em></div>'''
    return f'''<figure><figcaption>分数融合减去加权 RRF　·　95% 配对区间</figcaption>
    {rows}<div class="between scale"><span>−.01</span><b>0</b><span>+.01</span><span>+.02</span><span>+.03</span><span>+.04</span></div>
    <small>圆点为平均差值。竖线表示两者相等，左侧是退步，右侧是改善。</small></figure>'''


section('decision', '决策摘要', f'''
<div class="kicker">QuillAgent　/　检索评测　·　03</div>
<h1>怎样证明 RAG 检索更好？</h1>
<p class="lead">论文助手先找资料，再据此作答。这个过程叫检索增强生成（RAG）。如果只换两份搜索榜单的合并方式，正确论文会更靠前吗？</p>
<div class="verdict"><strong>保留当前加权 RRF</strong>
<p>当前做法按名次给分，候选方案还看原始分差。让两者用同一批候选，逐题比前十名的排序质量。新方案均分更高，但证据还不足以判胜。</p>
<div class="numbers"><div>当前方案<b>{baseline:.6f}</b></div><div>分数融合<b>{candidate:.6f}</b></div><div>平均差值<b>{p['delta']:+.6f}</b></div></div>
<small>SciFact 英文标题与摘要　·　{o['queries']} 题　·　nDCG@10 衡量前十名中正确论文排得有多靠前，满分 1。</small></div>
<ol class="steps">
<li><a href="#test">先定判胜条件</a>　固定问题、标注和候选池。两种抽样区间都跨零，双侧检验 p = {p['p']:.6f}，尽管前 40 名的平均召回率提高了 {p['recall_40_delta']:.6f}。</li>
<li><a href="#transfer">沿证据路径查损失</a>　85 篇全文的留出组共 32 题。分数融合找到标注论文 17 题，原窗容纳完整引文 9 题，只取开头后剩 1 题。</li>
<li><a href="#claims">分开检查回答</a>　16 道跨篇旧回答能说明评审会在哪些细节上分歧。新方案还没有生成回答，答案和引用是否改善仍未知。</li>
</ol>
<p class="muted">面试前可直接读<a href="#interview">口述示例</a>，复盘工程细节可查<a href="#modules">模块目录</a>。全文和图表可离线阅读，外部文献需联网打开。</p>''')

section('design', '对照设计', f'''
<p>两次搜索如果连问题都换了，就很难分清是系统变强，还是这次的题更容易。先给每道题列出已知正确的论文，再让五种方法在同一份材料上交卷。</p>
<h3>公开题库与本地选择</h3>
<p><a href="https://arxiv.org/abs/2104.08663">BEIR 论文</a>用多种数据集比较检索器。这里只选其中的 <a href="https://huggingface.co/datasets/BeIR/scifact/blob/main/README.md">SciFact</a>，每篇英文论文的标题和摘要合成一条，共 5,183 条。<a href="https://ir-datasets.com/beir.html">BEIR test 对应原作者 dev</a>，即公开开发集。我们只查有没有找对论文，不判科学论断真伪。</p>
<p>一条题目与一篇相关论文的对应关系叫正标注。训练集 {o['train_queries']} 题、{o['train_judgments']} 条正标注。确认集 {o['queries']} 题、{o['judgments']} 条正标注，涉及 {o['unique_papers']} 篇不同论文。未标注的论文按零分处理，可能漏掉实际有用的结果。</p>
<h3>同一批候选，三种合并规则</h3>
<p><b>先分别找。</b> BM25 按关键词命中、词的稀有程度和文档长度打分，使用项目分词与倒排索引，k₁ = 1.5，b = 0.75。E5 把问题和论文各自编码为一串数字，方向越接近，语义越相似。按<a href="https://huggingface.co/intfloat/multilingual-e5-small">模型卡</a>加前缀，最多读 512 个 token（模型的计数单位），对非填充位置求均值，向量归一后精确计算点积。</p>
<p><b>再合并。</b> 每路取前 40 名，按论文编号去重。两路合在一起有 {o['union_hits']} 题至少找到一篇正确论文，逐题计算的平均召回率为 {o['union_recall']:.3f}。候选池里都没找到的论文，后续怎么排序也补不回来。</p>
<p>① <a href="https://cormack.uwaterloo.ca/cormack/cormacksigir09-rrf.pdf">倒数排名融合（RRF）</a>让名次越靠前的论文得分越高。等权版两路各占一半。② 当前加权版把词法和向量的权重改为 0.3 和 0.7。③ 分数融合对每题每路分别做（原分 − 最低分）÷（最高分 − 最低分），再加权求和。全榜同分时该路都记 1。三种做法中，缺席该路记 0，同分按字符串编号升序，实验最后只留前 40。</p>
<h3>用训练题选权重，再锁定配置</h3>
<p>只在训练题上试九种词法权重，余下给向量。每题先算分，再让每题占同样的分量求平均，叫宏平均。训练分最高的权重是 {o['weight']}，写入锁文件并校验后才读取确认标注。这样能避免看完确认成绩再挑最有利的参数。</p>
{table('训练集选型 · 横向查看全部权重', ['词法权重', *o['train_ndcg']], [['nDCG@10', *(f'{v:.5f}' for v in o['train_ndcg'].values())]])}
<p>本地<a href="../../../eval/datasets/rag-protocol.v1.json">预登记协议</a>只指定一次主比较。其他系统方便排查原因。公开题库可能与模型预训练资料重合，模型卡列出 S2ORC，也无法据此认定具体论文已泄漏。</p>''')

section('test', '三条判胜门槛', f'''
<p>同一道题，先用新分减去旧分。把 {o['queries']} 个差值排开，有些题奖励更早的正确结果，有些题惩罚被挤到后面的论文。问题是，换一批类似题，这个均值有多稳？</p>
{intervals()}
<ol class="steps">
<li><b>排序改善要稳定　·　未通过</b><br>平均差值 {p['delta']:+.6f} 为正。协议还要求两条 95% 区间下端都大于零。两条下端都落到零左边，轻微退步仍与这组数据相容。</li>
<li><b>双侧检验 p &lt; 0.05　·　未通过</b><br>假设同题两方案可交换，随机颠倒差值的正负，观察模拟均值的绝对值有多常达到实测幅度。跳过零差，重复 100,000 次，极端次数与总次数各加一后相除，p = {p['p']:.6f}。这个数不能解释为新方案失败的概率。</li>
<li><b>前 40 名的召回率不得下降　·　通过</b><br>每题有几成正确论文进了前 40？Recall@40 从 {systems['rrf']['recall_40']:.6f} 到 {systems['convex']['recall_40']:.6f}，平均提高 {100*p['recall_40_delta']:.2f} 个百分点。</li></ol>
<h3>两种抽样的区别</h3>
<p>把每题的新旧分绑在一起，从 300 题中有放回地抽 300 次，算一次平均差。重复 10,000 轮，取第 2.5 和 97.5 百分位。这叫<a href="https://aclanthology.org/W04-3250.pdf">配对自助法（bootstrap）</a>。重复抽样能估计波动，题库大小仍然只有 300。</p>
<p>若两题共用同一篇正确论文，一次检索失败可能让两题同时丢分。把有共同正例的题连起来，间接相连也归一组，得到 {p['components']} 组。再整组抽取、组内每题等权。两种抽样及置换分别从随机种子 3401 开始。<a href="https://maroo.cs.umass.edu/pdf/IR-591.pdf">检索显著性研究</a>提供检验思路，具体分组与三条门槛由项目预先约定。</p>
<p class="note">三条需同时满足。此次无法判定优胜，也没有证明两者等效。即使全部通过，结论仍限于这套基准的重排前检索。</p>''')

section('scores', '五套方案与九项指标', f'''
<p>先看第一列分数，再看前 40 名能找回多少正确论文。等权 RRF 和分数融合的 Recall@40 相同，前十排序仍有差距。其余列用来解释差距，不能从中挑一列重新宣布胜负。</p>
{table('确认集 · 每题等权，分数越高越好', '方案 nDCG@10 P@5 P@10 MRR@10 MAP_cut@10 Recall@10 Recall@40 Hit@10 全中@10'.split(), [[names[k], *(f'{v[m]:.6f}' for m in metrics)] for k,v in systems.items()])}
<figure><figcaption>逐题比较 nDCG@10　·　分数融合相对加权 RRF</figcaption>
<div class="stack">{''.join(f'<i style="width:{p[k]*100/o["queries"]}%"></i>' for k in ('wins','ties','losses'))}</div>
<div class="between"><b>胜 {p['wins']}</b><span>平 {p['ties']}</span><b>负 {p['losses']}</b></div></figure>
<p>改问前十有没有至少一篇正确论文，新增命中 {o['new_hits']} 题，同时丢失 {o['lost_hits']} 题。两次搜索都命中但从第 7 升到第 1，排序会记为胜，命中状态仍相同。</p>
<p class="note"><b>退步案例 · 第 1272 题。</b> 唯一标注论文 17081238 在 BM25 第 4、向量第 40。加权 RRF 把它排第 7，分数融合却排到第 23。前十命中从 1 掉到 0，前四十召回率仍是 1。名次快照能定位这次损失，原始分差还要另查。</p>
<h3>用第 275 题手算一次</h3>
<p>分数融合把三篇标注论文排在第 1、7、30 名。@10 表示只看前十。图中列出原始排名，空位的论文没有正标注。</p>
<div class="ranks">{''.join(f'<span class="{"hit" if i in (1,7,30) else ""}">{i}</span>' for i in [*range(1,11),'…',30])}</div>
<p><b>排得好不好。</b> <a href="https://raw.githubusercontent.com/usnistgov/trec_eval/main/m_ndcg_cut.c">nDCG（归一化折损累计增益）</a>给第 r 名的正确论文 1 / log₂(r + 1) 分，再除以理想排序得分。第 30 名越过截断线，得零。</p>
<pre>实际 = 1 + 1 / log₂(8) ≈ 1.3333
理想 = 1 + 1 / log₂(3) + 1 / log₂(4) ≈ 2.1309
nDCG@10 = 实际 ÷ 理想 ≈ {(1+1/3)/(1+1/math.log2(3)+.5):.4f}</pre>
<p><b>首条和整榜。</b> 首个命中排名的倒数为 1/1 = 1，前十未命中记 0，跨题平均得到 MRR@10。沿榜单每遇到正例，就算一次到此为止的精确率。按 <a href="https://raw.githubusercontent.com/usnistgov/trec_eval/main/m_map_cut.c">TREC 的 MAP_cut 规则</a>，本题为 (1/1 + 2/7) ÷ 3 ≈ 0.4286。即使正例多于十篇，分母仍用全部正例数。</p>
<p><b>找得准不准、全不全。</b> P@5 = 1/5，P@10 = 2/10，分母是展示位置数。Recall@10 = 2/3，Recall@40 = 3/3，分母换成标注论文数。前十至少有一篇，Hit@10 = 1。漏了第 30 名那篇，全中@10 = 0。每题这样算完再平均，就得到上表。</p>''')

section('rrf', '纯词法结果的去向', '''
<p>有个值得追查的现象。E5 单路和加权 RRF 的前 40 召回率恰好相同。把两份榜单按题对齐后，300 题的前 40 集合逐题相同。看一次极端情形就能解释。</p>
<pre>加权 RRF = 0.3 / (60 + 词法名次) + 0.7 / (60 + 向量名次)
仅向量第 40 名　0.7 / 100 = 0.007000
仅词法第  1 名　0.3 /  61 ≈ 0.004918</pre>
<p>向量榜满 40 条且结果有效时，连向量末位的贡献都高过纯词法第一名。向量结果如果还被词法命中，分数只会更高。因此前 40 的成员已经确定，词法依然能改变两路都命中的论文顺序。这也解释了为什么前十指标可以变。</p>
<p class="note"><b>生产边界。</b> 应用 search() 保留整个并集。两路满额且候选有效时，纯词法候选进不了默认交给可用重排器的头 20 名，尾部仍保留。随后还有学术加权和预算控制。短榜、结果过滤和最终展示都要另查，不能推成「应用丢弃了所有关键词结果」。</p>''')


def compare(rows, caption, n):
    bars = ''
    for label, a, b in rows:
        bars += f'<div class="barlabel">{label}</div>'
        for v in (a, b):
            bars += f'<div class="bar"><span><i style="width:{100*v/n}%"></i></span><b>{v} / {n}</b></div>'
    return f'''<figure><figcaption>{caption}</figcaption>
    <div class="key"><b>加权 RRF</b><b>分数融合</b></div>{bars}</figure>'''


def split_block(split, followup):
    n = t[split]['queries']
    scope = {'H': 'H 留出组', 'D': 'D 开发组'}[split]
    s = t[split]['systems']
    group = c[split] if followup else s
    labels = (dict(prefix='前缀', lexical='字面匹配', center='固定居中', semantic='语义选择', upper='三点上限')
              if followup else dict(paper='搜到论文', page='搜到标注页', full='原窗放得下整句', prefix='取前缀后仍完整'))
    graph = compare([(v, group['rrf'][k], group['convex'][k]) for k,v in labels.items()],
                    scope + ' · 完整引文题数' if followup else scope + ' · 前五窗逐层命中题数', n)
    if followup:
        rows = []
        for key, a in group.items():
            assert a['chars'] == s[key]['clip_chars'] and a['lexical'] == s[key]['query']
            for k, label in labels.items():
                if k != 'upper':
                    rows.append([names[key], label, a[k], a[k+'_won'], a[k+'_lost'], a['chars'], a[k+'_tokens']])
        graph += table(f'{scope} · 相对各自前缀的得失', '方案 截取 命中题 新增 丢失 总字符 估算token'.split(), rows)
    else:
        for heading, keys in [
            ('方案 论文 页 原窗 前缀 字面 新增 丢失', 'paper page full prefix query gained lost'),
            ('方案 窗数 重复论文 异篇 同篇异页 位移窗 原窗token 前缀token 字面token',
             'windows redundant off_target wrong_page shifted full_tokens prefix_tokens query_tokens')
        ]:
            graph += table(scope + (' · 按窗统计与用量估算' if '窗数' in heading else ' · 按题统计，得失相对前缀'),
                           heading.split(), [[names[k], *(v[m] for m in keys.split())] for k,v in s.items()])
    return f'<div data-panel="{split}">{graph}</div>'


def switch(followup=False):
    return ('''<div class="switch"><div class="actions" role="group" aria-label="选择题组">
    <button data-split="H" aria-pressed="true">H 留出 32 题</button>
    <button data-split="D" aria-pressed="false">D 开发 16 题</button></div>''' +
            ''.join(split_block(g, followup) for g in 'HD') + '</div>')


corpus = t['corpus']
h = t['H']['systems']['convex']
section('transfer', '全文证据漏斗', f'''
<p>找到了论文，模型就能读到依据吗？换到本机 {corpus['pdfs']} 篇 PDF，逐层查论文、页码、原文窗口、送入上下文的片段。每题只认一个核验过的引文位置，有其他合理出处也可能被漏记。</p>
<p>用 PyMuPDF 2.1 抽出 {corpus['pages']:,} 页，另有 6 页因规范化文本不超过 80 字符被筛掉，没有做图像文字识别（OCR）。每页按 900 字符取窗，向后移动 680 字符再取，直到页末，共 {corpus['windows']:,} 窗。每题只传问题，沿用冻结权重。最多取前五窗，单窗必须完整包住引文，不能跨窗拼接。生产切块方法另有配置。</p>
<p>48 道中文合成题来自不同论文，覆盖八个领域。每域 2 题放入开发组 D，4 题放入留出组 H。两组来源互斥，分别看结果。问题与证据由模型复核，未经专家裁定，无法代表真实提问分布。</p>
{switch()}
<p>读 H 组的分数融合。32 题中，{32-h['paper']} 题没进目标论文，{h['paper']-h['page']} 题进了论文却错过证据页，{h['page']-h['full']} 题到对页但没放下整句，另有 {h['full']-h['prefix']} 题在截短时丢掉了原本完整的证据。每一步都可能让最终回答缺依据。</p>
<p>表中「重复论文」指这扇窗没有带来新论文，可能与异篇或同篇异页重叠。异篇只表示不在指定论文里。BM25 有些题凑不满五窗，按实际条数计。token 为项目逐窗估算，未计提示词和输出。</p>
<h3>第一次截取尝试</h3>
<p>每窗最多给 450 个字符。前缀从头拿，字面匹配把英文数字串和单个汉字去重，挑完整匹配出现次数最多的一段，同分或零命中取最早。两种方法等长。H 分数融合移动了 {h['shifted']}/{h['windows']} 窗，估算用量由 {h['prefix_tokens']:,} 增至 {h['query_tokens']:,} token。五个系统均零新增、零丢失。D 分数融合从 1 到 2 的变化没有在 H 重现。</p>''')

section('crop', '等长截取的跟进', f'''
<p class="note"><b>探索性结果。</b> 看过上一节后才登记这个问题。沿用相同 48 题和两个系统的前五窗，没有独立新题。这一节的 H 也已被看过。</p>
<p>若证据常在后半段，可以先试固定居中。再让 E5 对每窗开头、居中、末尾三段分别打分，选与问题最相近的一段。短窗全留，起点重合就去重，同分选最早。标注只在选完后用来计分。假如事先知道引文位置，三个位置任选其一能达到的题数就是三点上限，无法直接部署。</p>
{switch(True)}
<p>H 分数融合的前缀、居中、语义分别保留 1、6、7 题。相对前缀多 6 题，换成更强的对照「居中」只多 1 题。D 加权 RRF 上语义还少 1 题。不能把这点差距归为稳定优势。</p>
<h3>多保住一道题，实际是哪几道变了？</h3>
<p>看 H 组的分数融合。把固定居中换成语义选择，H15 和 H39 恢复了完整引文，H47 却丢了开头。两次改好、一次退步，加起来才是表里多出的 1 题。下面两个例子的位置从窗口开头算起，左端计入，右端不计入。</p>
{table('为什么同样取末尾，结果会相反', ['题目与位置','原句区间','居中取 225 至 675','末尾取 450 至 900'], [
  ['H15 · 加权 RRF 第 2 名','[608, 792)','缺尾部','完整'],
  ['H47 · 分数融合第 2 名','[437, 569)','完整','缺开头 13 个字符']
])}
<p><b>下一步先解决什么？</b> 两种排名都只为同样的 17 道题找到了标注论文。分数融合加语义截取后，剩下的 25 道失分题中，15 道没进目标论文，7 道没到目标页，1 道到页却没拿到整句，2 道在截取时丢失。优先检查前两类的跨语言召回。重新挑选截取位置救不回前五个片段里根本没有的句子。<a href="transfer/failures.md">查看逐题得失与定位</a></p>
<p><b>等长仍有代价。</b> H 分数融合居中约 15,752 token，语义约 16,113。单 CPU 会话 4 线程，模型加载 {c['load_seconds']:.3f} 秒，48 个问题、去重后 {c['windows']} 个原窗和 {c['crops']} 个候选片段，编码与选择花了 {c['score_seconds']:.3f} 秒。这是整批墙钟时间，不能当作线上单题延迟。没有生成答案，推理账单未知。</p>''')

protocol = data('../../../eval/datasets/rag-claims.v1')
first, second = (data('claims/judge-' + k) for k in ('first', 'second'))
assert first.keys() == second.keys() and len(first) == protocol['units']['tasks']
audit = []
for axis, label in [('coverage','事实覆盖'), ('support','相邻引文支持'), ('citations','引文有用')]:
    items = []
    for q in sorted(first):
        a, b = first[q][axis], second[q][axis]
        for k in sorted(a) if isinstance(a, dict) else range(len(a)):
            items.append((q, a[k], b[k]))
    n = len(items)
    assert n == protocol['units'][axis]
    u, v = (sum(r[i] for r in items) for i in (1,2))
    diff = [q for q,x,y in items if x != y]
    expected = (u*v + (n-u)*(n-v)) / n**2
    value = (1-len(diff)/n-expected)/(1-expected) if expected < 1 else None
    audit.append([label, f'{u}/{n}', f'{v}/{n}', f'{n-len(diff)}/{n}',
                  '未定义' if value is None else f'{value:.4f}', '、'.join(diff) or '无'])


section('claims', '旧回答的跨篇双评', f'''
<p><b>独立档案 · industry-v1。</b> 这 16 题要求对照两篇论文，每题两项必答事实，共 32 个单元。题内按 E 编号去重，共 43 条引文。评审用的是旧回答和当时的公开摘要材料。它们与上面的检索方案没有同题配对关系，分数分开报告。</p>
<p>按<a href="../../../eval/datasets/rag-claims.v1.json">本地评分规则</a>，事实覆盖要求答对且保留关键限定、单位与归属。相邻引文支持还要求该事实旁标出的资料合起来足以证明它。引文有用按每个 E 编号计，只要至少一次实质支撑邻近论断就算 1。两条引文一起够用时，多挂一条无用引文会影响引文有用这一项。</p>
<p>同一 GPT-6 Luna xhigh 模型开两个新上下文，一次正序，一次逆序，分别闭卷评分。保留两份，不选高分，也不把它们当成两名独立专家。</p>
{table('两个评审各自的通过数与一致性', ['维度','正序','逆序','判定一致','Cohen κ','分歧题号'], audit)}
<h3>为什么一致率很高，κ 仍然很低</h3>
<p>κ（kappa）扣除按两轮通过比例随机打分也可能得到的一致。引文有用这一项，逆序 43 条全判通过。正序不管把哪两条判为无用，都会有 41 条和逆序一致。实际一致率为 41/43，按两轮通过比例算出的偶合一致率也等于 (41/43 × 1) + (2/43 × 0) = 41/43，所以 κ 为 0。如果两轮全给相同常量，分母会是零，此时 κ 未定义。</p>
<pre>预期一致率 = 两轮通过率相乘 + 两轮未通过率相乘
κ = (实际一致率 − 预期一致率) ÷ (1 − 预期一致率)</pre>
<p><b>X037a 第二单元。</b> 逆序认为「有效组合」没有保留收益限定，覆盖与支持一起扣分。<b>X001a 的 E3、X049b 的 E2。</b> 正序分别质疑具体粒度的支持和仅标题提到模型名，逆序给分。两轮差异提示需要逐条裁定，无法据此确定哪轮更准。</p>
<p>复算时用题号对齐两份评分，前两项按单元顺序，第三项按 E 编号配对。逐项相等数除以分母即实际一致率。页面只展示汇总和争议摘要，不包含原始证据正文。</p>''')

section('research', '方法与来源', '''
<p>先区分「应观察什么」和「多好才接受」。以下资料支持评测设计，实际样本、公式参数、截断深度和判胜阈值由本地协议指定。</p>
<ul>
<li><a href="https://developers.openai.com/api/docs/guides/evaluation-best-practices">OpenAI Evals 最佳实践</a>建议围绕具体任务取样、持续回归并校准评审。<a href="https://developers.openai.com/api/docs/guides/agent-evals">Agent Evals</a>介绍怎样从执行记录定位失败。文档里的示例目标无法替代本地验收标准。</li>
<li><a href="https://github.com/google/adk-docs/blob/main/docs/evaluate/criteria.md">Google ADK 评测准则</a>把工具调用、执行轨迹和耗时等列为可观察对象。<a href="https://docs.cloud.google.com/gemini/platform/models/evaluation/define-metrics">Google Cloud 指标说明</a>区分依据支撑与幻觉。一次检索命中不能同时证明这些能力。</li>
<li><a href="https://github.com/beir-cellar/beir/blob/main/beir/retrieval/evaluation.py">BEIR 评测器</a>说明怎样用题目与相关文档标注评分。<a href="https://github.com/usnistgov/trec_eval/blob/main/README">NIST trec_eval</a>支持按检索结果文件复核。应同时检查题号覆盖、同分顺序与截断规则。</li>
<li><a href="https://papers.neurips.cc/paper_files/paper/2024/file/27245589131d17368cccdfa990cbf16e-Paper-Datasets_and_Benchmarks_Track.pdf">RAGChecker</a>把回答拆成可核验的论断，帮助区分检索漏证和生成误用。<a href="https://aclanthology.org/2023.emnlp-main.398.pdf">ALCE</a>分别考察引文有没有用、需要依据的内容有没有被支撑。上节采用本地双评规则，不能对标这两篇论文的系统分数。</li>
</ul>''')

sources = {s['url']: s['title'] for file in ('sources','stats-sources') for s in data('methodology/'+file)}
fields = dict(pain='痛点', sample='样本与分母', primary='主指标', formula='计算方法', secondary='辅助指标',
              method='对照设计', failure='失败模式', gate='验收边界', evidence='证据位置', command='复算或检查')
modules = data('methodology/modules')
assert len(modules) == 16
cards = ''
for i, m in enumerate(modules, 1):
    assert m.keys() == set(fields) | {'id','title','status','sources'}
    refs = ''.join('<li>'+link(url, sources.get(url, url))+'</li>' for url in m['sources'])
    content = ''.join(f'<dt>{label}</dt><dd>{escape(m[k])}</dd>' for k,label in fields.items())
    cards += f'''<details class="module" id="mod-{escape(m['id'])}"><summary>
    <b>{i:02}　{escape(m['title'])}</b><small>{escape(m['status'])}</small></summary>
    <code>{escape(m['id'])}</code><dl>{content}<dt>参考来源</dt><dd><ul>{refs}</ul></dd></dl></details>'''
section('modules','模块评测目录', '''
<p>先看每项已经测到哪里，再展开查看样本、指标、失败模式和验收方式。逻辑测试能检查代码行为，模型表现需要对应的质量样本。模块命令涉及的依赖与预算各不相同。</p>
<div class="actions"><input id="search" type="search" aria-label="搜索模块全文" placeholder="搜索模块、指标、命令…">
<button id="expand">展开全部</button><button id="fold">收起全部</button></div>
<p id="matches" role="status">16 / 16 个模块</p>''' + cards)

section('verify', '复算与代价', '''
<p>在仓库根目录，使用已有的后端虚拟环境依次运行。两条评测都读取冻结记录，合计输出 26 项指标，零外部推理只适用于这一步。</p>
<pre>./scripts/qa run --eval rag-scifact
./scripts/qa run --eval rag-transfer</pre>
<p><b>前 6 项。</b> 两个主方案的 nDCG@10、两者之差、Recall@40 之差、双侧 p 值、是否达标（本次为 0）。核对权重锁和排名快照后按正例名次重算。名次 0 表示未进前 40。</p>
<p><b>后 20 项。</b> D 和 H 两组 × 加权 RRF 和分数融合两方案 × 原窗、前缀、字面、居中、语义五种保留口径。单位都是完整保留指定引文的题数。离线复算验证的是评分逻辑与冻结记录的一致性，无法验证新模型的输出。</p>
<h3>如何排除评分器算错</h3>
<p>原实验用 pytrec_eval-terrier 0.5.11 对九份训练榜和五份确认榜逐题核对 nDCG、MAP_cut、两档 Recall 和两档 P，最大绝对差分别为 2.22 × 10⁻¹⁶ 和 1.11 × 10⁻¹⁶。另造 13 个正例只命中首名的样本，MAP_cut@10 应为 1/13。MRR、Hit 与全中根据名次另算。独立还原 RRF 顺序，300 题都相符。</p>
<h3>重建需要哪些成本</h3>
<p>原实验在 arm64 CPU 上运行。SciFact 语料编码含加载与写缓存 165.35 秒，加载向量与建索引 0.60 秒，训练选型 4.72 秒，确认批次 1.72 秒。全文语料编码与缓存 185.75 秒，其余索引、查询、检索和首次切片共 1.39 秒。单次本机计时会受平台、批次、量化配置影响。PDF 重建还依赖本机材料与解析版本。历史出题、审阅等未披露的费用仍为未知。</p>
<details><summary>查看仓库内的协议、数据和复核材料</summary>
<p>这些相对链接需要保留仓库目录。正文、图表与模块搜索均可单文件使用。</p><ul>''' +
''.join('<li>'+'　'.join(link(f'{k}/{file}', label+suffix) for file,suffix in [('report.md','报告'), ('result.json','结果')])+'</li>'
        for k,label in [('official','公开对照'),('transfer','全文诊断'),('crop','截取跟进'),('claims','跨篇双评')]) +
'''<li><a href="methodology/research.md">研究笔记</a>　<a href="methodology/data-audit.md">数据审查</a>　<a href="methodology/modules.json">模块清单</a></li>
<li><a href="../../../eval/baselines/rag-scifact.json">正例名次</a>　<a href="../../../eval/baselines/rag-choice.json">训练锁</a>　<a href="../../../eval/rag_score.py">确认评分器</a></li>
<li><a href="../../../eval/datasets/rag-transfer.v1.json">全文协议</a>　<a href="../../../eval/datasets/rag-crop.v1.json">截取协议</a>　<a href="source/reproduction.md">重建说明</a></li>
<li><a href="claims/judge-first.json">正序记录</a>　<a href="claims/judge-second.json">逆序记录</a></li></ul></details>''')

section('interview','面试口述与追问', '''
<blockquote>我想知道，把关键词和语义搜索的名次融合改成分数融合，能不能把有用论文排得更靠前。我先固定两路候选，用 809 道训练题选权重，锁定后再用 300 题同题比较。前十排序均分提高了约 0.016，前四十召回也提高了约 4.17 个百分点。但按题和按共享论文抽样的区间都跨零，双侧 p 值约 0.085，所以保留原配置。<br><br>进一步查全文发现，32 道留出题里，新方案的前五窗有 9 题包含完整引文，只取开头后只剩 1 题。这个损失值得查。现有实验还不能说明最终回答更准。</blockquote>
<details><summary>为什么不直接拿分最高的方案上线？</summary><p>挑最高均分会忽略抽样误差，还可能把偶然领先当成稳定收益。即使检索通过门槛，也要用按来源隔离的新题，固定生成模型与上下文预算，核对答案、引用、拒答、延迟和费用。</p></details>
<details><summary>怎么区分没找到和没用好？</summary><p>逐题保留候选、重排后结果、最终输入片段和回答。目标页没进榜先查召回与排序，进榜后丢句查裁剪，整句已经给到却答错才继续查生成和引用。这里的新实验只追到片段。</p></details>
<details><summary>怎么把语义截取的线索变成可靠证据？</summary><p>预先固定语义与居中两种切法、相同预算和判定规则，用全新来源做配对。除完整证据题数，还应检查答案支持率与额外编码耗时。旧 H 组已经用于观察，只能帮助解释机制。</p></details>
<p><a href="#decision">回到决策摘要 ↑</a>　<a href="../../../eval/README.md">评测操作指南 ↗</a></p>''')

nav, main = '', ''
for i, (key, title, body) in enumerate(chapters, 1):
    nav += f'<a href="#{key}"><span>{i:02}</span>{title}</a>'
    heading = '' if i == 1 else f'<h2><span>{i:02}</span>{title}</h2>'
    main += f'<section id="{key}">{heading}{body}</section>'
page = f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>怎样证明 RAG 检索更好？ · QuillAgent 面试手册</title><style>{read('source/report.css')}</style></head>
<body><aside><header><a href="#decision">QuillAgent　/　RAG</a>
<button id="menu" aria-expanded="false" aria-controls="nav">目录</button></header>
<nav id="nav">{nav}<button id="print">打印完整报告</button></nav></aside>
<main>{main}</main><script>{read('source/report.js')}</script></body></html>'''
assert not set(re.findall('href="#([^"]+)"',page)) - set(re.findall('id="([^"]+)"',page))
(ROOT/'index.html').write_text(page, encoding='utf-8')
