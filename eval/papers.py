"""八篇样本的清单。

每篇对应一种失败模式，挑样本时按"哪种解析器可能在它身上出错"来选，
不挑好解析的。纯扫描件按产品边界不在样本内。
"""

from dataclasses import dataclass
from pathlib import Path

# 样本目录，与 QuillAgent 仓库平级
CORPUS_DIR = Path(__file__).resolve().parents[2] / "论文合集"


@dataclass(frozen=True)
class Paper:
    """一篇样本。"""

    alias: str
    filename: str
    purpose: str


PAPERS: tuple[Paper, ...] = (
    Paper(
        alias="01-long-survey",
        filename="01_长篇综述_Schmidhuber_2015_Deep_Learning_in_Neural_Networks_An_Overview.pdf",
        purpose="长篇综述，88 页，测稳定性与耗时随页数的走势",
    ),
    Paper(
        alias="02-formula",
        filename="02_公式密集_Kingma_Welling_2014_Auto_Encoding_Variational_Bayes.pdf",
        purpose="公式密集，测 LaTeX 可编译率与结构相似度",
    ),
    Paper(
        alias="03-table",
        filename="03_表格实验报告_2024_Benchmark_Machine_and_Deep_Learning_Across_Tabular_Datasets.pdf",
        purpose="表格实验报告，测单元格还原",
    ),
    Paper(
        alias="05-chinese",
        filename="05_中文论文_基于深度学习的类别增量学习算法综述.pdf",
        purpose="中文论文，测字体、分词与行拼接",
    ),
    Paper(
        alias="06-thesis",
        filename="06_学位论文_NTU_2014_Deep_Learning_with_Application_to_Hashing.pdf",
        purpose="学位论文，112 页，测长文档内存与章节层级",
    ),
    Paper(
        alias="07-twocol",
        filename="07_IEEE双栏_He_2016_Deep_Residual_Learning_for_Image_Recognition_CVPR.pdf",
        purpose="IEEE 双栏，测阅读顺序",
    ),
    Paper(
        alias="08-figure",
        filename="08_图表多_Karras_2019_A_Style_Based_Generator_StyleGAN_CVPR.pdf",
        purpose="图表多，测图片与图注分离",
    ),
    Paper(
        alias="09-short",
        filename="09_四页短文_2026_blaris_Windowless_Random_Access_LZSS_for_Constrained_Microcontrollers.pdf",
        purpose="四页短文，测下限，页数少时固定开销最显眼",
    ),
)


def paper_path(paper: Paper) -> Path:
    """样本的绝对路径，顺手检查存在。"""
    path = CORPUS_DIR / paper.filename
    if not path.is_file():
        raise FileNotFoundError(f"样本缺失：{path}")
    return path


def find(alias: str) -> Paper:
    """按别名取样本。"""
    for paper in PAPERS:
        if paper.alias == alias:
            return paper
    raise KeyError(f"没有别名 {alias!r}，可选 {[p.alias for p in PAPERS]}")
