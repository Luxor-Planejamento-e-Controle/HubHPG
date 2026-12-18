"""Monta a especificação do Comitê Mensal HPG a partir das bases reais.

O deck é a saída, não a fonte: cada slide vira um objeto {t: <tipo>, ...} num
spec JSON, e daí saem as DUAS renderizações — o HTML (hub/comite.html) e o PPTX
(botão "Exportar PPTX"). Fonte única, dois formatos.

Mapa completo de slide × fonte: `_docs/COMITE_MAPEAMENTO.md`.

**Um deck por mês.** O DRE não é lido pela aba "Real x Orçado", que mostra só o
mês em que o operador deixou o arquivo — é lido da aba `DRE-Compet`, que tem
TODOS os meses lado a lado (a linha 6 marca, em cada bloco, o número do mês na
coluna do Realizado). Assim o deck tem seletor de mês e nunca fica preso num mês
velho. As bases não-DRE (plantel, estação, vendas) entram no mês que elas têm;
quando o mês pedido não existe na base, o slide vira `pendente` dizendo isso.

Uso:
    python tools/build_comite.py          # todos os meses com dado
    python tools/build_comite.py 06/2026  # só esse mês
"""
import calendar
import json
import base64
import os
import hashlib
import io
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from dotenv import dotenv_values

# tools/ vive na raiz do repo desde a reorganizacao: a raiz E o site.
REPO = Path(__file__).resolve().parent.parent
HUB = REPO
OUT = HUB / "assets" / "comite"
sys.path.insert(0, str(REPO / "scripts"))

# Caminhos do Drive e helpers vêm do pipeline que já roda — não duplicar.
from PGSemanalReport import (                                    # noqa: E402
    DRIVE_ROOT, EMB_COMERCIAIS, ESTACAO_MONTA_BASE, MAPA_VENDAS_DIR,
    _controle_plantel, _estacao_dirs, _latest_by_yymmdd, _latest_estacao_master,
    _load, _norm, _s, _to_num, caminho_curto, headcount_de,
)
# os resolvedores de fonte compartilhados anotam ali o arquivo que escolheram
from PGSemanalReport import _FONTES_USADAS as _FONTES_COMPARTILHADAS   # noqa: E402

ROTINAS = Path(r"C:/Users/Arthur/repos/LuxorMonthlyP-CRoutines")
# Saída do extractor: ele grava AO LADO DE SI MESMO (ver DRE_HIST, abaixo). Na Azure
# não há este repo nem G:; o executor (tools/roda_pedido.py) baixa do Blob a cópia que
# o próprio extractor sobe e aponta as HPG_* abaixo para ela.
DRE_DIR = Path(os.getenv("HPG_DRE_DIR") or (ROTINAS / "DRE Data"))
PLANTEL_DIR = ROTINAS / "PlantelHPG"

# Os xlsx anuais do DRE, na pasta que o próprio LxDREdataExtractor usa como fonte
# (BASE_REPORTS). Havia cópia deles em `Ambiente de testes`, e era de lá que o slide de
# Investimentos lia — a de 2026 estava parada em 18/03/2026, cinco meses atrás, sem
# nada sinalizando: `pend()` só dispara quando o arquivo SOME, e a cópia velha existe.
# `Ambiente de testes` está deprecated (26/08/2026): a Controladoria migrou para os
# repositórios do GitHub e o que ficou lá ninguém mais atualiza.
DRE_ANUAL_DIR = Path(os.getenv("HPG_DRE_ANUAL_DIR") or (
    r"G:/Drives compartilhados/Luxor Controladoria/Relatórios Gerenciais"
    r"/RELATORIOS - OPERAÇÃO HARAS E FAZENDA PG"
))


def _dre_anual(ano: int, entidade: str) -> Path:
    """xlsx anual do DRE, na VERSÃO mais nova. `entidade` é o sufixo do nome:
    'HPG - HARAS', 'FPG - CASA'.

    A controladoria versiona no nome — 'DRE 2026 HPG - HARAS.xlsx', depois ' v2',
    ' v3'. O caminho era fixo no nome sem sufixo, que é justamente o mais ANTIGO:
    em 21/09/2026 a pasta tinha v3 de 16/09 17:45 e o comitê lia a cópia de 11/09
    17:59. Escolhe pelo número de versão e, no empate, pelo mtime."""
    pasta = DRE_ANUAL_DIR / str(ano) / "Fluxo de Caixa e DRE"
    base = f"DRE {ano} {entidade}"
    cands = [f for f in pasta.glob(f"{base}*.xlsx") if not f.name.startswith("~$")]
    if not cands:
        return pasta / f"{base}.xlsx"      # inexistente: quem chama avisa

    def _versao(f: Path) -> tuple[int, float]:
        m = re.search(r"\bv(\d+)\b", f.stem, re.I)
        return (int(m.group(1)) if m else 0, f.stat().st_mtime)

    escolhido = max(cands, key=_versao)
    if len(cands) > 1:
        print(f"  [DRE] {len(cands)} versões de {base!r}; usando {escolhido.name} "
              f"(outras: " + ", ".join(sorted(f.name for f in cands
                                              if f != escolhido)) + ")")
    return escolhido


DRE_HARAS = _dre_anual(2026, "HPG - HARAS")
# NÃO é fonte do comitê — a seção CASA/FPG sai do DRE_Historico, igual ao resto do
# financeiro (ver _docs/COMITE_MAPEAMENTO.md, pendência 3). Fica declarada só para
# quem for procurar o arquivo do ano não concluir que ele foi esquecido.
DRE_CASA = _dre_anual(2026, "FPG - CASA")  # noqa: F401
BASE_BI = REPO / "bases" / "base_bi.parquet"

MESES = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
         "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
ABR = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]

avisos = []
def aviso(m):
    if m not in avisos:
        avisos.append(m)
        print(f"  [aviso] {m}")


def _json_default(o):
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, (datetime, date)):
        return o.isoformat()[:10]
    raise TypeError(f"tipo não serializável: {type(o).__name__}")


def num(v):
    if v is None or isinstance(v, str):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(f) else f


def pend(n, titulo, sub, fonte, motivo, edita=None):
    """Slide sem conteúdo ainda.

    `edita` diz QUAL editor abre esse slide quando ele é de conteúdo humano
    (comentários, exposições, manejo, fotos). Sem isso o deck marcava o slide
    como `t="pendente"` e o botão Editar ficava apagado — o slide só virava
    editável DEPOIS de já ter conteúdo, que é o contrário do que se precisa:
    quem abre o deck vazio é justamente quem vai escrever."""
    s = {"t": "pendente", "n": n, "titulo": titulo, "sub": sub, "fonte": fonte, "motivo": motivo}
    if edita:
        s["edita"] = edita
    return s


def brl_curto(v):
    if v is None:
        return "—"
    # meio pra longe do zero, como a planilha: o format arredonda o binário e
    # 3.050.000 saía 'R$ 3,0M' com a tabela ao lado dizendo R$ 3.050k
    s, a = ("-" if v < 0 else ""), abs(v)
    if a >= 1e6:
        return f"{s}R$ {int(a / 1e5 + 0.5) / 10:.1f}M".replace(".", ",")
    if a >= 1e3:
        return f"{s}R$ {int(a / 1e3 + 0.5)}k"
    return f"{s}R$ {int(a + 0.5)}"


def brl_mil(v):
    """R$ 22k / R$ 2.038k — os slides de vendas, todos na base mil (pedido do
    Arthur, 30/09: o mês em reais e o acumulado em milhões não se comparavam).
    Meio pra longe do zero, como a planilha."""
    if v is None:
        return "—"
    return f"{'-' if v < 0 else ''}R$ {int(abs(v) / 1000 + 0.5):,}k".replace(",", ".")


def brl_cheio(v):
    """R$ 102.500 — valor inteiro com milhar, como o relatório escreve."""
    if v is None:
        return "—"
    return ("-" if v < 0 else "") + "R$ " + f"{abs(v):,.0f}".replace(",", ".")


def brl_k(v):
    """R$30k / R$105k — a coluna VALOR dos contratos de embrião. Arredonda como o
    relatório (meio vai pro par: 22.500 sai R$22k, 51.750 sai R$52k)."""
    if not v:
        return "—"
    return ("-" if v < 0 else "") + f"R${round(abs(v) / 1000):.0f}k"


# ------------------------------------------------------------ nomes como o haras
# As planilhas guardam nome de animal e de pessoa em caixa alta e sem acento
# ("JUSTICA DA PAO GRANDE", "SERGIO MUNIZ"); o relatório da Ana escreve com acento
# e abrevia o sufixo do haras ("Damasco da PG"). O dicionário cobre as palavras
# que aparecem nos slides — palavra fora dele fica como veio, sem adivinhação.
ACENTOS = {
    "JUSTICA": "JUSTIÇA", "MUSICA": "MÚSICA", "BEGONIA": "BEGÔNIA", "TRES": "TRÊS",
    "CORACOES": "CORAÇÕES", "IMPERIO": "IMPÉRIO", "INVENCIVEL": "INVENCÍVEL",
    "XODO": "XODÓ", "FEITICO": "FEITIÇO", "LEGITIMO": "LEGÍTIMO", "PAVAO": "PAVÃO",
    "PETUNIA": "PETÚNIA", "ACAUA": "ACAUÃ", "CAPADOCIA": "CAPADÓCIA", "RETA": "RETÃ",
    "ATLANTICO": "ATLÂNTICO", "ATALNTICO": "ATLÂNTICO", "OPERA": "ÓPERA",
    "NEGOCIO": "NEGÓCIOS", "NEGOCIOS": "NEGÓCIOS", "LEILAO": "LEILÃO",
    "EMBRIAO": "EMBRIÃO", "EMBRIOES": "EMBRIÕES", "RECEPTORA": "RECEPTORA",
    "PECUARIA": "PECUÁRIA", "AGROPECUARIA": "AGROPECUÁRIA", "JOSE": "JOSÉ",
    "JOAO": "JOÃO", "SERGIO": "SÉRGIO", "TARCISIO": "TARCÍSIO", "VINICIUS": "VINÍCIUS",
    "JULIO": "JÚLIO", "NIOBIO": "NIÓBIO", "OASIS": "OÁSIS", "PLATAO": "PLATÃO",
    "PICANCO": "PICANÇO", "ANTONIO": "ANTÔNIO", "MARCIO": "MÁRCIO", "FABIO": "FÁBIO",
    "ROGERIO": "ROGÉRIO", "LUCIO": "LÚCIO", "LIDIA": "LÍDIA", "LUDIA": "LÚDIA",
    "CAMPEA": "CAMPEÃ", "CAMPEAO": "CAMPEÃO", "COBERTURA": "COBERTURA",
    "SEMEN": "SÊMEN", "ALCATEIA": "ALCATEIA", "ALCATÉIA": "ALCATEIA",
    "CANCELAMENTO": "CANCELAMENTO", "REPOSICAO": "REPOSIÇÃO", "CONFIRMACAO": "CONFIRMAÇÃO",
    "GARANHAO": "GARANHÃO", "MEAIPE": "MEAÍPE", "NACIONAL": "NACIONAL", "EXPOSICAO": "EXPOSIÇÃO",
}
PARTICULAS = {"DA", "DE", "DO", "DAS", "DOS", "E", "COM", "PARA", "EM", "A", "O", "AS", "OS",
              "NA", "NO", "NAS", "NOS", "À", "AO", "POR"}


def _acentua(txt: str) -> str:
    return " ".join(ACENTOS.get(p, p) for p in str(txt or "").split())


def nome_animal(txt: str, curto: bool = True) -> str:
    """Nome de animal em CAIXA ALTA, acentuado; `curto` troca 'DA PAO GRANDE' por
    'DA PG' (é como a Ana escreve nos slides de estação)."""
    s = _acentua(" ".join(str(txt or "").upper().split()))
    if curto:
        s = re.sub(r"\bDA PAO GRANDE\b", "DA PG", s)
    return s


def titulo_pt(txt: str) -> str:
    """'DAMASCO DA PAO GRANDE' -> 'Damasco da PG'; 'A DEFINIR' -> 'A Definir'."""
    s = _acentua(" ".join(str(txt or "").upper().split()))
    s = re.sub(r"\bPAO GRANDE\b", "PG", s)
    out = []
    for i, p in enumerate(s.split()):
        if p in ("PG", "MH", "EAO", "ABCCMM", "RJ", "CTE", "GTA", "DNA", "TI", "II", "III",
                 "IV", "V", "VI", "XV", "XVI", "XXIX", "XX", "XXX", "N19", "I"):
            out.append(p)
        elif i and p in PARTICULAS:
            out.append(p.lower())
        else:
            out.append("-".join(x[:1] + x[1:].lower() for x in p.split("-")))
    return " ".join(out)


def pessoa_curta(txt: str) -> str:
    """Contraparte do contrato como o relatório mostra: sem o percentual, no máximo
    três nomes e sem terminar em 'de/da'. Contrato com dois compradores ('25% FULANO
    / 25% BELTRANO') vira 'Fulano Sobrenome / Beltrano'."""
    s = str(txt or "").strip()
    if not s:
        return "—"
    s = re.split(r"\s+-\s+", s)[0]                   # 'MARCOS REZENDE - HARAS ...'
    partes = [re.sub(r"^\s*\d+([.,]\d+)?\s*%\s*", "", p).strip() for p in s.split("/")]
    partes = [p for p in partes if p]

    def encurta(p, n):
        ws = titulo_pt(p).split()[:n]
        while len(ws) > 1 and ws[-1].upper() in PARTICULAS:
            ws.pop()
        return " ".join(ws)
    if len(partes) > 1:
        return f"{encurta(partes[0], 2)} / {encurta(partes[1], 1)}"
    return encurta(partes[0], 3)


# ==================================================================== DRE
# Fonte: DRE_Historico.xlsx — a base consolidada que o LxDREdataExtractor gera e
# que o LuxorP&CHub já lê. É ela, e NÃO o "DRE 2026 HPG - HARAS.xlsx":
#   - o arquivo do ano tem só o mês em que o operador deixou a aba de resumo, e
#     em 03/08/2026 estava em fevereiro, com a coluna Orçado zerada;
#   - o histórico traz os 12 meses, Haras (HPG) e Casa (FPG), Competência e
#     Caixa, com Orçado e Realizado de verdade (jun/26 bate com o deck oficial).
# O DRE_Historico é DERIVADO: quem o gera é o LxDREdataExtractor, e ele grava o
# resultado AO LADO DE SI MESMO (OUTPUT_PATH = pasta do próprio script). Havia uma
# segunda cópia do extractor no Drive e, portanto, uma segunda saída; o build escolhia a
# mais recente das duas. Não escolhe mais — a do Drive é a saída de um extractor de
# 15/07, versão anterior à do repo, e a pasta está deprecated.
#
# Fonte única cobra um preço: ela pode estar velha sem parecer velha. Daí a guarda em
# `_dre_hist` — se o xlsx anual mudou DEPOIS do último rebuild, o fechamento novo ainda
# não entrou na base. Foi exatamente o caso em 26/08/2026: julho ajustado em 18/08 e a
# base do repo parada em 11/08, sem EMBRIÕES PRODUZIDOS (82.500) nem as baixas de
# estoque. O deck sairia com julho pela metade e sem reclamar de nada.
DRE_HIST = DRE_DIR / "DRE_Historico.xlsx"
_hist_cache = {}

# rótulo -> arquivo efetivamente aberto neste run. Vai para o spec e de lá para a
# auditoria: o que o build LEU, não o que alguém escreveu que ele lê.
_FONTES: dict = {}


def _registra(rotulo, caminho):
    """Anota a fonte e devolve o caminho, para caber em linha de chamada."""
    if caminho is not None:
        _FONTES[rotulo] = Path(caminho)
    return caminho


# Fonte que não é arquivo no disco: tabela do Supabase, arquivo da aba Plantel no
# bucket, card do Trello. A auditoria mostra de onde veio e quando mudou LÁ. Antes
# ela citava a cópia que o build guarda em _cache, e a idade saía "0 dias" porque
# era a data do build, não a do dado.
_FONTES_REMOTAS: dict = {}


def _iso_local(s):
    """ISO do Supabase/Trello (UTC, com 'Z' ou fuso) para a hora local sem fuso,
    como a data de arquivo das outras fontes."""
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo:
        d = d.astimezone().replace(tzinfo=None)
    return d.isoformat(timespec="minutes")


def _registra_remoto(rotulo, arquivo, caminho, quando):
    _FONTES.pop(rotulo, None)
    _FONTES_REMOTAS[rotulo] = {"arquivo": arquivo, "caminho": caminho, "pasta": "",
                               "modificado": _iso_local(quando)}


_dre_hist_cache = []


def _quando(p: Path) -> datetime:
    return datetime.fromtimestamp(p.stat().st_mtime)


def _dre_hist():
    """A base do repo de rotinas, avisando se ela ficou para trás dos xlsx anuais.

    O aviso sai UMA vez por run: a função é chamada tanto na checagem de existência
    quanto na leitura."""
    if _dre_hist_cache:
        return _dre_hist_cache[0]
    if not DRE_HIST.exists():
        return None
    dia = lambda p: _quando(p).strftime("%d/%m/%Y")
    # a base é derivada dos anuais; anual mais novo que ela = fechamento fora da base
    atrasos = [f for f in (DRE_HARAS, DRE_CASA)
               if f.exists() and _quando(f) > _quando(DRE_HIST)]
    if atrasos:
        aviso(f"DRE_Historico é de {dia(DRE_HIST)}, mais antigo que "
              + ", ".join(f"{f.name} ({dia(f)})" for f in atrasos)
              + f" — o fechamento novo NÃO está na base. Rode LxDREdataExtractor.py "
                f"em {DRE_DIR} com o mês do fechamento (desde 25/09/2026 o incremental "
                f"relê o mês que já existe e regera as bases longas inteiras) ou TUDO "
                f"para refazer também a Base DRE dos outros meses; "
                f"_rebuild.py não serve, derruba Base DRE Geral e Base YTD)")
    print(f"  [dre] base de {dia(DRE_HIST)} — {DRE_HIST}")
    _dre_hist_cache.append(_registra("DRE histórico", DRE_HIST))
    return DRE_HIST


def le_historico():
    """Base DRE Geral (mês) + Base YTD (acumulado), já filtradas para 2026."""
    if _hist_cache:
        return _hist_cache
    DRE_HIST = _dre_hist()
    if DRE_HIST is None:
        return {}
    geral = pd.read_excel(DRE_HIST, sheet_name="Base DRE Geral")
    ytd = pd.read_excel(DRE_HIST, sheet_name="Base YTD")
    for d in (geral, ytd):
        d["dt"] = pd.to_datetime(d["Data de Fechamento"])
        d["mes"] = d["dt"].dt.month
        d["ano"] = d["dt"].dt.year
    _hist_cache["geral"], _hist_cache["ytd"] = geral, ytd
    return _hist_cache


def meses_fechados(cc="HPG", modelo="Competência", ano=2026):
    """Mês só tem DRE no deck quando ACABOU, tem realizado lançado e a base foi
    extraída DEPOIS do fim dele.

    A primeira condição não era necessária até 26/08/2026. O
    `_rebuild.py` corta o mês corrente (`r["data"] <= cutoff`); o `rebuild_all()`
    do próprio extractor, não — e é ele que precisa ser usado, porque o
    `_rebuild.py` só escreve a Base DRE. Resultado: rodar o rebuild no dia 26
    trouxe agosto com 26 dias de lançamento, e o deck padrão virou um mês pela
    metade. Mês corrente parece fechado porque tem realizado; só a data diz que
    não está.

    A terceira veio em 30/09/2026: a base de 25/09 trazia R$ 1,2 mil de setembro
    (lançamento adiantado, contra R$ 7,5 mi de agosto), e a partir de 01/10 só o
    calendário deixaria setembro entrar com o DRE quase vazio. Base extraída antes
    de o mês acabar não tem como conter o fechamento dele."""
    h = le_historico()
    if not h:
        return []
    hoje = datetime.now()
    limite = 12 if ano < hoje.year else hoje.month - 1   # ano futuro não chega aqui
    base = _quando(DRE_HIST).date()
    fim = lambda mm: _mes_seguinte(date(ano, mm, 1)) - timedelta(days=1)
    g = h["geral"]
    g = g[(g["Centro de Custo"] == cc) & (g["Modelo"] == modelo) & (g["ano"] == ano)]
    lancados = g.groupby("mes")["Realizado"].apply(lambda x: x.abs().sum())
    return sorted(int(m) for m, s in lancados.items()
                  if s and int(m) <= limite and fim(int(m)) < base)


def _mes_seguinte(d: date) -> date:
    """Primeiro dia do mês depois do de `d`."""
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def pct(orc, real):
    """∆ % = (realizado − orçado) / |orçado|. Sem orçado não existe percentual."""
    if not orc:
        return None
    return (real - orc) / abs(orc)


def _linhas_dre(df, col_orc, col_real, so_subtotal=False, so_com_valor=False):
    """Três níveis, tirados de Grupo/Subgrupo/É Subtotal:
        0 = linha do GRUPO (Receita Bruta, Custos e Despesas, Resultado…)
        1 = SUBGRUPO (Volumoso e Concentrado, Despesas com Pessoal…)
        2 = natureza folha
    Antes tudo que era `É Subtotal` virava nível 0, e o slide saía com quase toda
    linha em dourado e negrito — sem hierarquia nenhuma pra ler.

    Nome repetido em grupos diferentes (Sanidade aparece em Custos e em Despesas)
    ganha o grupo entre parênteses; sem isso a mesma palavra aparecia duas vezes
    com números diferentes.
    """
    linhas = []
    for _, r in df.sort_values("Ordem").iterrows():
        sub = bool(r["É Subtotal"])
        if so_subtotal and not sub:
            continue
        orc, real = num(r[col_orc]) or 0.0, num(r[col_real]) or 0.0
        if so_com_valor and not orc and not real and not sub:
            continue
        nome = str(r["Natureza de Lançamento"]).strip()
        grupo = "" if pd.isna(r["Grupo"]) else str(r["Grupo"]).strip()
        subg = "" if pd.isna(r["Subgrupo"]) else str(r["Subgrupo"]).strip()
        nivel = 0 if (not subg or subg == nome and not grupo) else (1 if sub else 2)
        if subg == nome and grupo and grupo != nome:
            nivel = 1
        if not subg or grupo == nome:
            nivel = 0
        linhas.append({"nome": nome.title(), "nivel": nivel, "grupo": grupo.title(),
                       "v": [orc, real, (real - orc) / 1000.0, pct(orc, real)]})
    vistos = {}
    for l in linhas:
        vistos[l["nome"]] = vistos.get(l["nome"], 0) + 1
    for l in linhas:
        if vistos[l["nome"]] > 1 and l["grupo"] and l["grupo"] != l["nome"]:
            l["nome"] = f"{l['nome']} ({l['grupo']})"
        l["total"] = l["nivel"] == 0        # compat: o render antigo lia `total`
        del l["grupo"]
    return linhas


# ---------------------------------------------------------------- gabarito oficial
# As abas "Real x Orçado" das planilhas anuais são a FACE do relatório: a mesma
# lista de linhas, na mesma ordem, que a Ana levava ao comitê. O slide era montado
# com `so_subtotal=True` sobre a base long-format, e isso derrubava 12 linhas do
# resumo do Haras — entre elas "Baixa de Estoque por Venda" (-81.500) e "por
# Mortes e Doações" (-241.250), que o haras confere todo mês e que são naturezas,
# não subtotais.
#
# Agora a aba oficial dá a ORDEM e o RÓTULO, e a base long-format dá o VALOR (é
# ela que tem o histórico; a aba só traz o mês corrente e o YTD). Linha do
# gabarito que não existir na base sai do slide em vez de sair zerada, senão o
# deck inventaria uma linha que o relatório não tem.
_GABARITO_CACHE: dict = {}

# A aba escreve alguns rótulos de um jeito e a base de outro. Chave = rótulo
# oficial normalizado; valor = rótulo na base.
SINONIMOS_DRE = {
    "RECEITABRUTA": "RECEITA OPERACIONAL BRUTA",
    "RECEITAOPERACIONALLIQUIDA": "RECEITA OPERACIONAL LIQUIDA",
    "CUSTOSDEVENDA": "CUSTOS DE VENDAS",
    "CUSTOSEDESPESAS": "CUSTOS E DESPESAS OPERACIONAIS",
    "CUSTOS": "CUSTOS INDIRETOS DE PRODUÇÃO",
    "CLETADESEMEN": "COLETA DE SEMEN",
    "RESULTADOAPOSINVESTIMENTOS": "RESULTADO APÓS OS INVESTIMENTOS",
    "ARRENDAMENTODEPASTODLUDIA": "DESPESAS - ARRENDAMENTO D. LÚDIA - HARAS",
    "ARRENDAMENTOVASSOURAS": "DESPESAS - ARRENDAMENTO Vassouras - HARAS",
    # Casa/FPG: a face e a base batizam as receitas de formas diferentes
    "CASA": "RECEITAS - CASA",
    "RECEITASCOMLOCACAO": "LOCAÇÃO DA CASA",
    "RECEITASFINANCEIRAS": "RECEITAS ADM/FINANCEIRAS",
    "RECEITALIQUIDALOCACAO": "RECEITA LIQUIDA - LOCAÇÃO",
    # a comissão da locação — sem isso a linha saía zerada no acumulado da
    # Casa enquanto a Receita Líquida já vinha descontada
    "DEDUCOES": "DEDUÇÕES E IMPOSTOS",
    "DESPESAS": "DESPESAS - GERAIS",
    # No modelo CAIXA a face chama de "Resultado" o que a base chama de "Fluxo
    # de Caixa" — mesma linha, nome diferente. Como alternativa (o Competência
    # tem "Resultado Operacional" de verdade), entra na lista de fallback.
}

# Alternativas testadas em ordem quando o rótulo da face não existe na base.
ALTERNATIVAS_DRE = {
    "RESULTADOOPERACIONAL": ["FLUXO DE CAIXA ANTES DOS INVESTIMENTOS"],
    "RESULTADOAPOSINVESTIMENTOS": ["FLUXO DE CAIXA APÓS OS INVESTIMENTOS",
                                   "FLUXO DE CAIXA LÍQUIDO APÓS INVESTIMENTOS"],
}

# Subtotais que a FACE imprime e a base não tem como linha própria: somam-se os
# componentes, que é o que a planilha faz na célula.
SOMAS_DRE = {
    "DEDUCOESECANCELAMENTOS": ["Cancelamentos", "Custos de Venda"],
    "DESPESASARRENDAMENTOS": ["Arrendamento de Pasto - D. Lúdia", "Arrendamento Vassouras"],
}


def _chave_dre(x) -> str:
    x = unicodedata.normalize("NFKD", str(x)).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]", "", x)


def gabarito(arquivo: Path, aba: str) -> list[str]:
    """Rótulos do resumo oficial, na ordem em que ele os imprime."""
    chave = (str(arquivo), aba)
    if chave in _GABARITO_CACHE:
        return _GABARITO_CACHE[chave]
    fora: list[str] = []
    try:
        d = pd.read_excel(arquivo, sheet_name=aba, header=None)
        for i in range(len(d)):
            nome = str(d.iat[i, 0]).strip()
            # as duas primeiras linhas são título e cabeçalho das colunas
            if i < 2 or nome in ("nan", "") or nome.lower().startswith("dre "):
                continue
            if nome not in fora:
                fora.append(nome)
    except Exception as exc:
        aviso(f"não deu pra ler o gabarito {arquivo.name}/{aba}: {exc!r} — "
              f"o resumo sai na ordem da base")
    _GABARITO_CACHE[chave] = fora
    return fora


def _na_ordem_oficial(linhas: list[dict], rotulos: list[str]) -> list[dict]:
    """Reordena e renomeia as linhas da base conforme o gabarito."""
    if not rotulos:
        return linhas
    por_chave: dict[str, dict] = {}
    # `_linhas_dre` desambigua nome repetido pondo o grupo entre parênteses
    # ("Sanidade (Despesas)" e "Sanidade (Custos E Despesas Operacionais)"). O
    # relatório oficial imprime só uma "Sanidade", a do bloco de Custos — então
    # o nome-base também vira chave, e quando há mais de um candidato vence o de
    # maior valor absoluto, que é o do bloco principal (Sanidade -23.143 contra
    # -5.249; Manutenção -84.875 contra -10).
    # Desempate entre "Sanidade (Despesas)" e "Sanidade (Custos ...)": vence o
    # SUBTOTAL, que é a linha que a face imprime. Só no empate entre dois
    # subtotais (ou dois detalhes) o maior valor decide — escolher pelo valor
    # sozinho elegia a natureza errada assim que o YTD trouxe mais linhas.
    def _peso(l):
        return (1 if l.get("nivel", 2) <= 1 else 0,
                max(abs(l["v"][0] or 0), abs(l["v"][1] or 0)))
    for l in linhas:
        por_chave.setdefault(_chave_dre(l["nome"]), l)
        base = re.sub(r"\s*\(.*\)\s*$", "", l["nome"])
        if base != l["nome"]:
            ch_base = _chave_dre(base)
            se_ja = por_chave.get(ch_base)
            if se_ja is None or _peso(l) > _peso(se_ja):
                por_chave[ch_base] = l
    fora = []
    for rot in rotulos:
        ch = _chave_dre(rot)
        l = por_chave.get(ch) or por_chave.get(_chave_dre(SINONIMOS_DRE.get(ch, "")))
        for alt in ALTERNATIVAS_DRE.get(ch, []):
            if l is not None:
                break
            l = por_chave.get(_chave_dre(alt))
        if l is None and ch in SOMAS_DRE:
            partes = [por_chave.get(_chave_dre(x)) or
                      por_chave.get(_chave_dre(SINONIMOS_DRE.get(_chave_dre(x), "")))
                      for x in SOMAS_DRE[ch]]
            partes = [x for x in partes if x]
            if partes:
                o = sum(x["v"][0] or 0 for x in partes)
                r = sum(x["v"][1] or 0 for x in partes)
                fora.append({"nome": rot, "nivel": 0, "total": True,
                             "v": [o, r, (r - o) / 1000.0, pct(o, r)]})
                continue
        if l is None:
            # O relatório imprime a linha mesmo zerada (ÓVULOS, REAVALIAÇÃO DO
            # PLANTEL e FORMAÇÃO DE PASTAGEM não tiveram movimento em agosto). A
            # base só guarda linha com valor, então a linha sai daqui com zero —
            # some do slide era pior: quem confere procura a linha e não acha.
            fora.append({"nome": rot, "nivel": 2, "total": False,
                         "v": [0.0, 0.0, 0.0, None]})
            continue
        # o rótulo que vale é o do relatório oficial, não o da base
        fora.append({**l, "nome": rot})
    return fora


def dre_mes(cc, modelo, ano, m, **kw):
    h = le_historico()
    if not h:
        return []
    g = h["geral"]
    df = g[(g["Centro de Custo"] == cc) & (g["Modelo"] == modelo)
           & (g["ano"] == ano) & (g["mes"] == m)]
    return _linhas_dre(df, "Orçado", "Realizado", **kw)


def dre_ytd(cc, modelo, ano, m, **kw):
    h = le_historico()
    if not h:
        return []
    y = h["ytd"]
    faixa = f"{m:02d}-Jan a {ABR[m-1]}"
    df = y[(y["Centro de Custo"] == cc) & (y["Modelo"] == modelo)
           & (y["ano"] == ano) & (y["Acumulado"] == faixa)]
    if df.empty:                       # a faixa é rotulada pelo mês final
        df = y[(y["Centro de Custo"] == cc) & (y["Modelo"] == modelo)
               & (y["ano"] == ano) & (y["mes"] == m) & (y["Acumulado"].str.startswith(f"{m:02d}-"))]
    return _linhas_dre(df, "Orçado YTD", "Realizado YTD", **kw)


# ------------------------------------------------ face do relatório (as linhas dela)
# O resumo do relatório da Ana não é a aba oficial inteira (48 linhas): é um
# recorte de 19, com três pesos de linha — grupo (preto), detalhe (cinza recuado)
# e resultado (faixa azul em negrito), fechando com a linha invertida em navy.
# Cada linha aponta para o rótulo da aba "Real x Orçado", que é de onde o VALOR
# sai (via _na_ordem_oficial, conferido 158/158 com a face em agosto/2026).
#   (rótulo no slide, rótulo na face oficial, estilo)
# Até jul/2026: o recorte de julho, que a versão corrigida de agosto (v3, 25/09)
# também usou.
GAB_RESUMO_ATE_JUL26 = [
    ("Receita Bruta", "Receita Bruta", "grupo"),
    ("Venda de Produtos", "Venda de Produtos", "det"),
    ("Receitas Financeiras", "Receitas Financeiras", "det"),
    ("Deduções e Cancelamentos", "Deduções e Cancelamentos", "grupo"),
    ("Cancelamentos", "Cancelamentos", "det"),
    ("Custos de Venda", "Custos de Venda", "det"),
    ("Receita Líquida", "Receita operacional - Líquida", "banda"),
    ("Custos e Despesas", "Custos E Despesas", "banda"),
    ("Custos", "Custos", "det"),
    ("Despesas", "Despesas", "det"),
    ("Arrendamentos", "Despesas - Arrendamentos", "det"),
    ("Resultado Operacional", "Resultado Operacional", "banda"),
    ("Variação Patrimonial", "Variação Patrimonial", "grupo"),
    ("Baixas de Estoque", "Baixas De Estoque", "grupo"),
    ("Por Venda", "Baixa De Estoque Por Venda", "det"),
    ("Mortes e Doações", "Baixa De Estoque Por Mortes E Doações", "det"),
    ("Resultado Patrimonial", "Resultado Patrimonial", "banda"),
    ("Investimentos", "Investimentos", "grupo"),
    ("Resultado após Invest.", "Resultado após Investimentos", "fim"),
]
# De ago/2026 em diante (pedido do Arthur, 28/09): entra Outras Receitas com o
# Haras, a Variação Patrimonial abre em embriões produzidos (Ativos Biológicos na
# face) e reavaliação, e Investimentos abre em dois — máquinas com
# infraestrutura, e animais e produtos. Rótulo na face em lista = soma das linhas.
GAB_RESUMO = [
    ("Receita Bruta", "Receita Bruta", "grupo"),
    ("Venda de Produtos", "Venda de Produtos", "det"),
    ("Outras Receitas com o Haras", "Outras Receitas com o Haras", "det"),
    ("Receitas Financeiras", "Receitas Financeiras", "det"),
    ("Deduções e Cancelamentos", "Deduções e Cancelamentos", "grupo"),
    ("Cancelamentos", "Cancelamentos", "det"),
    ("Custos de Venda", "Custos de Venda", "det"),
    ("Receita Líquida", "Receita operacional - Líquida", "banda"),
    ("Custos e Despesas", "Custos E Despesas", "banda"),
    ("Custos", "Custos", "det"),
    ("Despesas", "Despesas", "det"),
    ("Arrendamentos", "Despesas - Arrendamentos", "det"),
    ("Resultado Operacional", "Resultado Operacional", "banda"),
    ("Variação Patrimonial", "Variação Patrimonial", "grupo"),
    ("Embriões Produzidos", "Ativos Biologicos", "det"),
    ("Reavaliação de Plantel", "Reavaliação Do Plantel", "det"),
    ("Baixas de Estoque", "Baixas De Estoque", "grupo"),
    ("Por Venda", "Baixa De Estoque Por Venda", "det"),
    ("Mortes e Doações", "Baixa De Estoque Por Mortes E Doações", "det"),
    ("Resultado Patrimonial", "Resultado Patrimonial", "banda"),
    ("Investimentos", "Investimentos", "grupo"),
    ("Máquinas, Equipamentos e Infraestrutura", ["Máquinas e Equipamentos", "Infraestrutura"], "det"),
    ("Animais e Produtos", "Animais E Produtos", "det"),
    ("Resultado após Invest.", "Resultado após Investimentos", "fim"),
]
RESUMO_NOVO_DESDE = (2026, 8)
# Caixa e Casa no mesmo pedido (28/09), valendo também de ago/2026:
#  - o caixa segue o modelo do resumo, sem a parte patrimonial (não existe no caixa);
#  - na Casa, a Receita Bruta abre em Receita Casa e Receita Financeira, e a
#    "Receita Líquida - Locação" da face, que é a bruta menos as deduções (com a
#    financeira dentro), vira duas linhas: a locação líquida da comissão e a
#    receita líquida total.
GAB_CAIXA_NOVO = [l for l in GAB_RESUMO if l[0] not in (
    "Variação Patrimonial", "Embriões Produzidos", "Reavaliação de Plantel", "Baixas de Estoque",
    "Por Venda", "Mortes e Doações", "Resultado Patrimonial")]
GAB_CASA_NOVO = [
    ("CASA", None, "rotulo"),
    ("Receita Bruta", "Receita Bruta", "grupo"),
    ("Receita Casa", "Receitas - Casa", "det"),
    ("Receita Financeira", "Receitas Financeiras", "det"),
    ("Deduções", "Deduções", "det"),
    ("Receita Casa – Locação", ["Receitas - Casa", "Deduções"], "det"),
    ("Receita Líquida", "Receita Liquida - Locação", "banda"),
    ("Despesas Gerais", "Despesas Gerais", "grupo"),
    ("Desp. com Pessoal", "Despesa Com Pessoal", "det"),
    ("Manutenção", "Manutenção ( Servicos E Materiais)", "det"),
    ("Contas de Consumo", "Contas De Consumo", "det"),
    ("Materiais de Consumo", "Materiais De Consumo", "det"),
    ("Desp. Administrativas", "Despesas Administrativas", "det"),
    ("Tributos", "Tributos", "det"),
    ("Resultado Operacional", "Resultado Operacional", "banda"),
    ("Investimentos", "Investimentos", "grupo"),
    ("Resultado após Investimentos", "Resultado após Investimentos", "fim"),
]
GAB_CAIXA = [
    ("Receita Bruta", "Receita Bruta", "grupo"),
    ("Receita Líquida", "Receita operacional - Líquida", "banda"),
    ("Custos e Despesas", "Custos E Despesas", "banda"),
    ("Resultado Operacional", "Resultado Operacional", "banda"),
    ("Investimentos", "Investimentos", "grupo"),
    ("Resultado após Invest.", "Resultado após Investimentos", "fim"),
]
GAB_CASA = [
    ("CASA", None, "rotulo"),
    ("Receita Bruta", "Receita Bruta", "grupo"),
    ("Deduções", "Deduções", "det"),
    ("Receitas Financeiras", "Receitas Financeiras", "det"),
    ("Receita Líquida — Locação", "Receita Liquida - Locação", "banda"),
    ("Despesas Gerais", "Despesas Gerais", "grupo"),
    ("Desp. com Pessoal", "Despesa Com Pessoal", "det"),
    ("Manutenção", "Manutenção ( Servicos E Materiais)", "det"),
    ("Contas de Consumo", "Contas De Consumo", "det"),
    ("Materiais de Consumo", "Materiais De Consumo", "det"),
    ("Desp. Administrativas", "Despesas Administrativas", "det"),
    ("Tributos", "Tributos", "det"),
    ("Resultado Operacional", "Resultado Operacional", "banda"),
    ("Investimentos", "Investimentos", "grupo"),
    ("Resultado após Investimentos", "Resultado após Investimentos", "fim"),
]
# Linhas de Despesas Gerais que a Ana não trazia (em julho estavam zeradas).
# Com valor no mês elas ENTRAM, como detalhe — senão os detalhes não fecham com
# o total do grupo (agosto: Marketing -1.100 e Hospedagem Família +2.400).
CASA_EXTRAS = [("Marketing", "Marketing"), ("Hospedagem Família", "Hospedagem Familia")]


# Cartões do slide YTD, como os do relatório: valor em milhões com duas casas e,
# embaixo, a variação contra o orçado (em custo, variação positiva é economia).
#   (linha do resumo, rótulo do cartão, cor, é custo)
CARTOES_YTD = [("Receita Líquida", "Receita Líquida YTD", "navy", False),
               ("Custos e Despesas", "Custos e Despesas YTD", "azul", True),
               ("Resultado Operacional", "Res. Operacional YTD", "navy", False),
               ("Resultado Patrimonial", "Res. Patrimonial YTD", "vinho", False)]


def kpis_ytd(linhas: list[dict]) -> list[dict]:
    por = {l["nome"]: l["v"] for l in linhas}
    out = []
    for rot, rotulo, cor, custo in CARTOES_YTD:
        orc, real = (por.get(rot) or [0.0, 0.0])[:2]
        d = (real or 0.0) - (orc or 0.0)
        k = int(abs(d) / 1000 + 0.5)              # meio pra longe do zero, como o Excel
        seta, sinal = ("▲", "+") if d > 0 and k else ("▼", "-") if d < 0 and k else ("", "")
        cauda = " economia" if custo and d > 0 else " vs orç."
        valor = f"{'-' if real < 0 else ''}R$ {abs(real) / 1e6:.2f}M".replace(".", ",")
        c = {"v": valor, "l": rotulo, "s": f"{seta} {sinal}R${k:,}k{cauda}".replace(",", ".").strip(),
             "cor": cor}
        if cor != "vinho":                        # no vinho a linha fica rosa, como no relatório
            c["sc"] = "99FF99" if d > 0 else "FF9999"
        out.append(c)
    return out


def linhas_face(face: list[dict], gab: list, extras=None, depois_de=None) -> list[dict]:
    """Recorta a face oficial (saída de _na_ordem_oficial) no gabarito do slide."""
    por = {_chave_dre(l["nome"]): l for l in face}
    out = []
    for rot, rot_face, estilo in gab:
        if rot_face is None:
            out.append({"nome": rot, "estilo": estilo, "v": [None, None, None, None]})
            continue
        if isinstance(rot_face, list):
            ls = [por.get(_chave_dre(x)) for x in rot_face]
            o = sum(x["v"][0] or 0 for x in ls if x)
            r = sum(x["v"][1] or 0 for x in ls if x)
            v = [o, r, (r - o) / 1000.0, pct(o, r)]
        else:
            l = por.get(_chave_dre(rot_face))
            v = list(l["v"]) if l else [0.0, 0.0, 0.0, None]
        out.append({"nome": rot, "estilo": estilo, "v": v})
        if extras and rot == depois_de:
            for rot_x, face_x in extras:
                lx = por.get(_chave_dre(face_x))
                if lx and (abs(lx["v"][0] or 0) >= 0.5 or abs(lx["v"][1] or 0) >= 0.5):
                    out.append({"nome": rot_x, "estilo": "det", "v": list(lx["v"])})
    return out


# ------------------------------------------------------ análise de custos/despesas
# A lista é a do relatório dela: por subgrupo, as naturezas que ela acompanha,
# na ordem em que ela as apresenta — e não "tudo que teve valor". Duas páginas
# por tema, a linha TOTAL no topo de cada uma. Cada linha é casada na base pelo
# (Subgrupo, Natureza) — o nome repete entre blocos (Sanidade e Reprodução
# existem em Custos e em Despesas/Vassouras).
#   (rótulo, estilo, grupo da base, subgrupo, natureza)
_CUS = "CUSTOS E DESPESAS OPERACIONAIS"
_DES = "DESPESAS"
ANALISE_CUSTOS = [
    [("CUSTOS TOTAIS", "total", _CUS, "CUSTOS INDIRETOS DE PRODUÇÃO", "CUSTOS INDIRETOS DE PRODUÇÃO"),
     ("Volumoso e Concentrado", "sub", _CUS, "VOLUMOSO E CONCENTRADO", "VOLUMOSO E CONCENTRADO"),
     ("Manutenção de Pastagem", "folha", _CUS, "VOLUMOSO E CONCENTRADO", "MANUTENÇÃO DE PASTAGEM"),
     ("Ração", "folha", _CUS, "VOLUMOSO E CONCENTRADO", "RAÇÃO"),
     ("Feno e Alfafa", "folha", _CUS, "VOLUMOSO E CONCENTRADO", "FENO E ALFAFA"),
     ("Sanidade", "sub", _CUS, "SANIDADE", "SANIDADE"),
     ("Vacinas", "folha", _CUS, "SANIDADE", "VACINAS"),
     ("Internações e Tratamentos", "folha", _CUS, "SANIDADE", "INTERNAÇÕES E TRATAMENTOS"),
     ("Medic. Clínica", "folha", _CUS, "SANIDADE", "MEDICAMENTOS DE CLINICA"),
     ("Exames Clínicos", "folha", _CUS, "SANIDADE", "EXAMES CLINICOS"),
     ("Reprodução", "sub", _CUS, "REPRODUÇÃO", "REPRODUÇÃO"),
     ("Vet. Reprodução (Transf. Embrião)", "folha", _CUS, "REPRODUÇÃO",
      "VETERINARIOS DE REPRODUÇÃO - TRANSF. EMBRIÃO"),
     ("Fretes e Transportes (Reprodução)", "folha", _CUS, "REPRODUÇÃO", "FRETES E TRANSPORTES PARA REPRODUÇÃO"),
     ("Coleta Coberturas/Sêmen", "folha", _CUS, "REPRODUÇÃO", "COLETA DE COBERTURAS/SEMEN"),
     ("Medic. Reprodução", "folha", _CUS, "REPRODUÇÃO", "MEDICAMENTOS DE REPRODUÇÃO"),
     ("GTA e Exames (Reprodução)", "folha", _CUS, "REPRODUÇÃO", "GTA E EXAMES DE REPRODUÇÃO")],
    [("CUSTOS TOTAIS", "total", _CUS, "CUSTOS INDIRETOS DE PRODUÇÃO", "CUSTOS INDIRETOS DE PRODUÇÃO"),
     ("Pista", "sub", _CUS, "PISTA", "PISTA"),
     ("Com Exposição", "folha", _CUS, "PISTA", "COM EXPOSIÇÃO"),
     ("Consultoria Pista", "folha", _CUS, "PISTA", "CONSULTORIA PISTA"),
     ("Medicamento de Pista", "folha", _CUS, "PISTA", "MEDICAMENTOS E MATERIAL DE PISTA"),
     ("Dentista", "folha", _CUS, "PISTA", "DENTISTA"),
     ("CTE (Centro de Treinamento)", "folha", _CUS, "PISTA", "CTE (CENTRO DE TREINAMENTO)"),
     ("Suplemento Pista", "folha", _CUS, "PISTA", "SUPLEMENTO PISTA"),
     ("Frete de Pista", "folha", _CUS, "PISTA", "FRETE DE PISTA"),
     ("GTA e Exames de Pista", "folha", _CUS, "PISTA", "GTA E EXAMES DE PISTA"),
     ("Registros e Transf.", "sub", _CUS, "REGISTROS E TRANSFERENCIAS", "REGISTROS E TRANSFERENCIAS"),
     ("Técnico", "folha", _CUS, "REGISTROS E TRANSFERENCIAS", "TENICO"),
     ("ABCCMM (Associação)", "folha", _CUS, "REGISTROS E TRANSFERENCIAS", "ABCCMM (ASSOCIAÇÃO)")],
]
# O total da análise de despesas é Despesas + os dois arrendamentos: as duas
# páginas listam D. Lúdia e Vassouras embaixo dele, e o relatório de ago/26
# fecha assim nas duas versões (atualizada e v3). Julho foi apresentado com o
# total só de Despesas e fica como foi.
TOTAL_COM_ARRENDAMENTO_DESDE = (2026, 8)
DESPESAS_TOTAIS = ("DESPESAS TOTAIS", "total", _DES, None,
                   [(None, "DESPESAS"),
                    ("DESPESAS - ARRENDAMENTO D. LÚDIA - HARAS", "DESPESAS - ARRENDAMENTO D. LÚDIA - HARAS"),
                    ("DESPESAS - ARRENDAMENTO Vassouras - HARAS", "DESPESAS - ARRENDAMENTO Vassouras - HARAS")])
ANALISE_DESPESAS = [
    [DESPESAS_TOTAIS,
     ("Marketing", "sub", _DES, "MARKETING", "MARKETING"),
     ("Manutenção", "sub", _DES, "MANUTENÇÃO", "MANUTENÇÃO"),
     ("Veículos - Caminhão", "folha", _DES, "MANUTENÇÃO", "VEICULOS - CAMINHÃO"),
     ("Manutenção Instalações", "folha", _DES, "MANUTENÇÃO", "MANUTENÇÃO DE INSTALAÇÕES"),
     ("Veículos - Trator e Implementos", "folha", _DES, "MANUTENÇÃO", "VEÍCULOS - TRATOR E IMPLEMENTOS"),
     ("Manut. Máquinas e Equipamentos", "folha", _DES, "MANUTENÇÃO", "MANUTENÇÃO DE MÁQUINAS E EQUIPAMENTOS"),
     ("Consumo de Água e Luz", "sub", _DES, "CONSUMO DE ÁGUA E LUZ", "CONSUMO DE ÁGUA E LUZ"),
     ("Despesas com Pessoal", "sub", _DES, "DESPESAS COM PESSOAL", "DESPESAS COM PESSOAL"),
     ("Outras Desp. Pessoal", "folha", _DES, "DESPESAS COM PESSOAL", "OUTRAS DESPESAS COM PESSOAL"),
     ("Férias", "folha", _DES, "DESPESAS COM PESSOAL", "FÉRIAS"),
     ("Cesta Básica", "folha", _DES, "DESPESAS COM PESSOAL", "CESTA BÁSICA"),
     ("Rescisões", "folha", _DES, "DESPESAS COM PESSOAL", "RESCISÕES"),
     ("INSS", "folha", _DES, "DESPESAS COM PESSOAL", "INSS"),
     ("Uniformes/EPIs", "folha", _DES, "DESPESAS COM PESSOAL", "UNIFORMES E EPI´S"),
     ("Salário", "folha", _DES, "DESPESAS COM PESSOAL", "SALÁRIO"),
     ("FGTS", "folha", _DES, "DESPESAS COM PESSOAL", "FGTS")],
    [DESPESAS_TOTAIS,
     ("Desp. Administrativas", "sub", _DES, "DESPESAS ADMINISTRATIVAS", "DESPESAS ADMINISTRATIVAS"),
     ("Cobrança Adm. e Jurídica", "folha", _DES, "DESPESAS ADMINISTRATIVAS", "COBRANÇA ADM E JURÍDICA"),
     ("Custo RJ", "folha", _DES, "DESPESAS ADMINISTRATIVAS", "CUSTO RJ"),
     ("Despesas com Visitas", "folha", _DES, "DESPESAS ADMINISTRATIVAS", "DESPESAS COM VISITAS"),
     ("Arrendamento D. Lúdia", "sub", _DES, "DESPESAS - ARRENDAMENTO D. LÚDIA - HARAS",
      "DESPESAS - ARRENDAMENTO D. LÚDIA - HARAS"),
     ("Arrendamento de Pasto", "folha", _DES, "DESPESAS - ARRENDAMENTO D. LÚDIA - HARAS", "ARRENDAMENTO DE PASTO"),
     ("Arrendamento Vassouras", "sub", _DES, "DESPESAS - ARRENDAMENTO Vassouras - HARAS",
      "DESPESAS - ARRENDAMENTO Vassouras - HARAS"),
     ("Volumes e Concentrados", "folha", _DES, "VOLUMES E CONCENTRADOS", "VOLUMES E CONCENTRADOS"),
     ("Pessoal", "folha", _DES, "PESSOAL", "PESSOAL"),
     ("Reprodução", "folha", _DES, "REPRODUÇÃO", "REPRODUÇÃO"),
     ("Sanidade", "folha", _DES, "SANIDADE", "SANIDADE"),
     ("Resultado Operacional", "banda", "RESULTADO OPERACIONAL", None, "RESULTADO OPERACIONAL")],
]


def linhas_analise(ano: int, m: int, pagina: list) -> list[dict]:
    """Uma página da análise: cada linha do gabarito casada na base do mês."""
    h = le_historico()
    if not h:
        return []
    g = h["geral"]
    df = g[(g["Centro de Custo"] == "HPG") & (g["Modelo"] == "Competência")
           & (g["ano"] == ano) & (g["mes"] == m)]
    ch = lambda x: _chave_dre(x) if isinstance(x, str) else ""
    grupo_k = df["Grupo"].map(ch)
    sub_k = df["Subgrupo"].map(ch)
    nat_k = df["Natureza de Lançamento"].map(ch)
    def valor(grupo, sub, nat):
        sel = (nat_k == _chave_dre(nat)) & (grupo_k == _chave_dre(grupo))
        if sub:
            sel &= sub_k == _chave_dre(sub)
        cand = df[sel]
        if len(cand) > 1:
            # A base traz o bloco de Manutenção duas vezes (o principal e um bloco
            # residual de -760). O relatório mostra o principal: o de maior valor.
            cand = cand.assign(_p=cand["Orçado"].abs().fillna(0) + cand["Realizado"].abs().fillna(0)) \
                       .sort_values("_p", ascending=False).head(1)
        if cand.empty:
            return 0.0, 0.0
        r = cand.iloc[0]
        return num(r["Orçado"]) or 0.0, num(r["Realizado"]) or 0.0

    out = []
    for rot, estilo, grupo, sub, nat in pagina:
        # linha que soma várias da base: `nat` vem como lista de (subgrupo, natureza)
        pares = nat if isinstance(nat, list) else [(sub, nat)]
        if isinstance(nat, list) and (ano, m) < TOTAL_COM_ARRENDAMENTO_DESDE:
            pares = pares[:1]
        vs = [valor(grupo, sb, nt) for sb, nt in pares]
        orc, real = sum(v[0] for v in vs), sum(v[1] for v in vs)
        out.append({"nome": rot, "estilo": estilo,
                    "v": [orc, real, (real - orc) / 1000.0, pct(orc, real)]})
    return out


# ------------------------------- análise a partir de ago/2026: fixas + aberturas
# Pedido do Arthur em 28/09/2026. Os subgrupos são linhas fixas; as naturezas
# embaixo de cada um entram quando o realizado se afasta do orçado em pelo menos
# R$ 2 mil, para cima ou para baixo. Os dois arrendamentos são linhas fixas
# separadas: D. Lúdia abre nas naturezas dele, Vassouras nos blocos dele. Até
# julho vale a lista fixa do relatório da Ana (ANALISE_CUSTOS/ANALISE_DESPESAS),
# como foi apresentado.
ANALISE_DINAMICA_DESDE = (2026, 8)
VARIACAO_MINIMA = 2000.0
LINHAS_POR_PAGINA = 17
_LUDIA = "DESPESAS - ARRENDAMENTO D. LÚDIA - HARAS"
_VASSOURAS = "DESPESAS - ARRENDAMENTO Vassouras - HARAS"
FIXAS_CUSTOS = [("Volumoso e Concentrado", "VOLUMOSO E CONCENTRADO"), ("Sanidade", "SANIDADE"),
                ("Reprodução", "REPRODUÇÃO"), ("Pista", "PISTA"),
                ("Registros e Transf.", "REGISTROS E TRANSFERENCIAS")]
FIXAS_DESPESAS = [("Marketing", "MARKETING"), ("Manutenção", "MANUTENÇÃO"),
                  ("Consumo de Água e Luz", "CONSUMO DE ÁGUA E LUZ"),
                  ("Despesas com Pessoal", "DESPESAS COM PESSOAL"),
                  ("Desp. Administrativas", "DESPESAS ADMINISTRATIVAS")]
# blocos de Vassouras na ordem em que o relatório os lista
ORDEM_VASSOURAS = ["VOLUMES E CONCENTRADOS", "PESSOAL", "REPRODUÇÃO", "SANIDADE"]
# o rótulo curto que o relatório já usava para a natureza; o resto sai do nome da base
ROTULO_NATUREZA = {_chave_dre(nat): rot for pag in ANALISE_CUSTOS + ANALISE_DESPESAS
                   for rot, estilo, _g, _s, nat in pag if estilo == "folha" and isinstance(nat, str)}


# a base escreve a natureza em caixa alta e sem acento; estas são as palavras
# que aparecem nela (o nome de animal e de pessoa tem tratamento próprio)
ACENTOS_DRE = {"VERMIFUGO": "VERMÍFUGO", "VETERINARIO": "VETERINÁRIO", "VETERINARIOS": "VETERINÁRIOS",
               "VEICULOS": "VEÍCULOS", "MAQUINAS": "MÁQUINAS", "JURIDICOS": "JURÍDICOS",
               "JURIDICA": "JURÍDICA", "CLINICA": "CLÍNICA", "CLINICOS": "CLÍNICOS",
               "HONORARIOS": "HONORÁRIOS", "SERVICOS": "SERVIÇOS", "ESCRITORIO": "ESCRITÓRIO"}
SIGLAS_DRE = {"IR", "ABCMM", "ABCCMM", "TI", "RJ", "PG", "GTA", "DNA", "CTE", "EPI", "EPIS"}


def _rotulo_dre(nat: str) -> str:
    t = titulo_pt(" ".join(ACENTOS_DRE.get(w, w) for w in str(nat).upper().split()))
    t = re.sub(r"\((\w)", lambda mm: "(" + mm.group(1).upper(), t)
    return " ".join(w.upper() if w.upper().strip("()") in SIGLAS_DRE else w for w in t.split())


def _linha(nome, estilo, orc, real):
    return {"nome": nome, "estilo": estilo, "v": [orc, real, (real - orc) / 1000.0, pct(orc, real)]}


def _base_analise(ano: int, m: int, ytd: bool = False):
    """Linhas HPG/Competência do mês (ou do acumulado até o mês), com as colunas
    Orçado/Realizado de nome fixo, para a análise ler igual nos dois casos."""
    h = le_historico()
    if not h:
        return None
    if not ytd:
        g = h["geral"]
        return g[(g["Centro de Custo"] == "HPG") & (g["Modelo"] == "Competência")
                 & (g["ano"] == ano) & (g["mes"] == m)]
    y = h["ytd"]
    df = y[(y["Centro de Custo"] == "HPG") & (y["Modelo"] == "Competência") & (y["ano"] == ano)
           & (y["Acumulado"] == f"{m:02d}-Jan a {ABR[m-1]}")]
    return df.rename(columns={"Orçado YTD": "Orçado", "Realizado YTD": "Realizado"})


def paginas_analise(ano: int, m: int, tema: str, ytd: bool = False) -> list[list[dict]]:
    """Páginas da análise de custos (tema 'custos') ou de despesas ('despesas'):
    total no topo de cada página, subgrupos fixos, aberturas pela variação."""
    if (ano, m) < ANALISE_DINAMICA_DESDE and not ytd:
        fixas = ANALISE_CUSTOS if tema == "custos" else ANALISE_DESPESAS
        return [linhas_analise(ano, m, pag) for pag in fixas]
    df = _base_analise(ano, m, ytd)
    if df is None or df.empty:
        return []
    ch = lambda x: _chave_dre(x) if isinstance(x, str) else ""
    df = df.assign(_g=df["Grupo"].map(ch), _s=df["Subgrupo"].map(ch),
                   _n=df["Natureza de Lançamento"].map(ch),
                   _o=df["Orçado"].map(lambda x: num(x) or 0.0),
                   _r=df["Realizado"].map(lambda x: num(x) or 0.0))

    def subtotal(grupo, nat):
        c = df[(df["_g"] == _chave_dre(grupo)) & (df["_n"] == _chave_dre(nat)) & df["É Subtotal"].astype(bool)]
        if c.empty:
            return 0.0, 0.0
        # bloco repetido na base (o residual de Manutenção): vale o principal
        r = c.loc[(c["_o"].abs() + c["_r"].abs()).idxmax()]
        return r["_o"], r["_r"]

    def aberturas(grupo, subs):
        c = df[(df["_g"] == _chave_dre(grupo)) & df["_s"].isin([_chave_dre(s) for s in subs])
               & ~df["É Subtotal"].astype(bool)]
        c = c.assign(_p=c["_o"].abs() + c["_r"].abs()).sort_values("_p", ascending=False) \
             .drop_duplicates(["_s", "_n"]).sort_values(["Ordem", "_n"])
        out = []
        for _, r in c.iterrows():
            if abs(r["_r"] - r["_o"]) < VARIACAO_MINIMA:
                continue
            nome = ROTULO_NATUREZA.get(r["_n"]) or _rotulo_dre(r["Natureza de Lançamento"])
            out.append(_linha(nome, "folha", r["_o"], r["_r"]))
        return out

    blocos = []
    if tema == "custos":
        topo = _linha("CUSTOS TOTAIS", "total", *subtotal(_CUS, "CUSTOS INDIRETOS DE PRODUÇÃO"))
        for rot, sub in FIXAS_CUSTOS:
            blocos.append([_linha(rot, "sub", *subtotal(_CUS, sub))] + aberturas(_CUS, [sub]))
    else:
        d, lu, va = subtotal(_DES, "DESPESAS"), subtotal(_DES, _LUDIA), subtotal(_DES, _VASSOURAS)
        topo = _linha("DESPESAS TOTAIS", "total", d[0] + lu[0] + va[0], d[1] + lu[1] + va[1])
        for rot, sub in FIXAS_DESPESAS:
            blocos.append([_linha(rot, "sub", *subtotal(_DES, sub))] + aberturas(_DES, [sub]))
        blocos.append([_linha("Arrendamento D. Lúdia", "sub", *lu)] + aberturas(_DES, [_LUDIA]))
        # Vassouras abre nos blocos dele (Volumes e Concentrados, Pessoal...), que
        # na base são os subgrupos de Despesas que não são os principais nem o de
        # D. Lúdia; entram pela mesma regra de variação
        principais = {_chave_dre(s) for _, s in FIXAS_DESPESAS} | {_chave_dre(_LUDIA), _chave_dre(_VASSOURAS)}
        vass = {s for s in df.loc[df["_g"] == _chave_dre(_DES), "Subgrupo"].dropna()
                if _chave_dre(s) not in principais}
        vass = sorted(vass, key=lambda s: (ORDEM_VASSOURAS.index(s) if s in ORDEM_VASSOURAS else 99, s))
        abre = [_linha(ROTULO_NATUREZA.get(_chave_dre(s)) or _rotulo_dre(s), "folha", *subtotal(_DES, s))
                for s in vass]
        blocos.append([_linha("Arrendamento Vassouras", "sub", *va)]
                      + [l for l in abre if abs(l["v"][1] - l["v"][0]) >= VARIACAO_MINIMA])
    # O Resultado Operacional fechava a análise de despesas; desde set/2026 ele
    # aparece só no resumo financeiro (pedido do Arthur, 03/11/2026).

    # página: o total no topo e blocos inteiros; bloco maior que a página quebra
    # e repete o subgrupo
    paginas, atual = [], [topo]
    for b in blocos:
        while b:
            cabe = LINHAS_POR_PAGINA - len(atual)
            if len(b) <= cabe:
                atual += b
                b = []
            elif len(atual) > 1:
                paginas.append(atual)
                atual = [topo]
            else:
                atual += b[:cabe]
                paginas.append(atual)
                atual = [topo]
                b = [dict(b[0], nome=b[0]["nome"] + " (cont.)")] + b[cabe:]
    paginas.append(atual)
    return paginas


# =========================================================== Investimentos (S09)
def slides_investimentos(m, ano):
    """Compra de animais e produtos, de janeiro até o mês do deck, mês a mês.

    Em set/2026 o slide chegou a mostrar só o mês, com todos os blocos da aba;
    o Arthur corrigiu em 28/09: o comitê olha só Animais e Produtos, e no
    acumulado do ano — o formato do relatório (v3 de agosto inclusive). Obra e
    máquina aparecem no resumo financeiro, na abertura de Investimentos."""
    titulo = f"INVESTIMENTOS — COMENTÁRIOS {ano}"
    sub = ""
    if not DRE_HARAS.exists():
        return [pend(9, titulo, sub, DRE_HARAS.name, "arquivo não encontrado")]
    import openpyxl
    # único slide que não sai do DRE_Historico; sem registrar, o caminho dele não
    # aparecia na auditoria — e foi por isso que a cópia de março passou meses despercebida
    _registra("DRE anual (Haras)", DRE_HARAS)
    wb = openpyxl.load_workbook(DRE_HARAS, data_only=True, read_only=True)
    ws = wb["Investimentos"]
    idx = {nm.lower(): i + 1 for i, nm in enumerate(MESES)}
    por_mes, k, bloco = {}, None, None
    for r in ws.iter_rows(values_only=True):
        a = str(r[0]).strip().upper() if r[0] is not None else ""
        b = str(r[1]).strip() if len(r) > 1 and r[1] is not None else ""
        v = num(r[2]) if len(r) > 2 else None
        if a.startswith("INVESTIMENTOS -"):
            k = idx.get(a.split("-", 1)[1].strip().split("/")[0].lower())
            bloco = None
            continue
        if k is None:
            continue
        if a in BLOCOS_INVEST:
            bloco = BLOCOS_INVEST[a]
            if bloco == "ANIMAIS E PRODUTOS":
                por_mes[k] = {"total": v or 0.0, "itens": []}
            continue
        if bloco == "ANIMAIS E PRODUTOS" and v is not None and a:
            por_mes[k]["itens"].append({"desc": desc_investimento(b, a), "valor": v})
    wb.close()
    # Compra parcelada vem uma linha por parcela: nov/2026 teve 60 de R$ 1.500 (os
    # dois 25% do embrião Fetiche Car × Majestoso Elfar) e o mês saiu numa página
    # de 65 linhas, ilegível. Mesma descrição e mesmo favorecido viram uma linha.
    for x in por_mes.values():
        grupos = {}
        for it in x["itens"]:
            grupos.setdefault(it["desc"], []).append(it["valor"])
        x["itens"] = [{"desc": d if len(vs) == 1 else
                       f"{d} — {len(vs)}× {brl_cheio(vs[0])}" if len(set(vs)) == 1 else
                       f"{d} — {len(vs)} lançamentos", "valor": sum(vs)}
                      for d, vs in grupos.items()]
    meses = []
    for k in range(1, m + 1):
        x = por_mes.get(k) or {"total": 0.0, "itens": []}
        meses.append({"mes": MESES[k - 1], "rotulo": f"{ABR[k-1]}/{str(ano)[2:]}", "atual": k == m,
                      "total": x["total"],
                      "itens": x["itens"] or [{"desc": "Sem compra de animais e produtos registrada no mês",
                                               "valor": 0.0}]})
    # Página: a altura que o layout dá a cada mês (faixa + linhas) contra o que
    # cabe sem a fonte encolher além do mínimo dele; ano cheio vira duas páginas.
    cabe = (712 - 124.2) / 0.85
    paginas, atual, alt = [], [], 0.0
    for x in meses:
        h = 31.2 + 28.9 * len(x["itens"]) + 3.3
        if atual and alt + h > cabe:
            paginas.append(atual)
            atual, alt = [], 0.0
        atual.append(x)
        alt += h
    paginas.append(atual)
    return [{"t": "lista_mes", "n": 9,
             "titulo": titulo + (f" ({i}/{len(paginas)})" if len(paginas) > 1 else ""),
             "sub": sub, "meses": pg} for i, pg in enumerate(paginas, 1)]

# bloco da aba Investimentos -> rótulo do slide
BLOCOS_INVEST = {"INFRAESTRUTURA": "INFRAESTRUTURA", "INSTALAÇÕES": "INSTALAÇÕES",
                 "FORMAÇÃO DE PASTAGEM": "FORMAÇÃO DE PASTAGEM",
                 "MÁQUINAS E EQUIPAMENTOS": "MÁQUINAS E EQUIPAMENTOS",
                 "COMPRA DE ANIMAIS E PRODUTOS": "ANIMAIS E PRODUTOS"}
def desc_investimento(desc: str, quem: str) -> str:
    """Linha da compra como o relatório escreve: 'Ref. Canc. 25% Nióbio da PG — IV
    Semana de Negócios PG (Vitor Bezerra de Menezes Picanço)'. Tira a data que a
    controladoria cola no fim e troca os separadores; o texto continua o dela."""
    # só a primeira linha: o resto da célula é 'PARCELA 02-30' e 'OBS: ...', com a
    # quebra do Excel escapada como _x000D_
    d = re.split(r"_x000[dD]_|[\r\n]", str(desc or ""))[0]
    d = " ".join(re.sub(r"[\[\]]", " ", d).split())       # 'LE CANTON]' numa das parcelas
    d = re.sub(r"(?i)\s*[-–]?\s*PARCELA\s*\d+\s*[-/]\s*\d+\s*$", "", d)
    # a controladoria cola no fim o mês de referência ('- AGOSTO/2026') e, às
    # vezes, a cláusula inteira do contrato; no slide a compra é uma linha só
    d = re.sub(r"(?i)\s*[-–]?\s*(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)[A-ZÇ]*/20\d\d\b.*$", "", d)
    d = re.sub(r"\s*-?\s*\d{2}/\d{2}/\d{4}\s*$", "", d)            # data no fim
    d = re.sub(r"(?i)\bREF\.?\s*CANCELAMENTO\b", "REF. CANC.", d)
    d = re.sub(r"(?i)^(COMPRA DE )?0(\d)\b", lambda mm: (mm.group(1) or "") + mm.group(2), d)
    partes = [x.strip() for x in re.split(r"\s+-\s+", d) if x.strip()]
    curto = partes[0] if partes else d
    for x in partes[1:]:
        if len(curto) + len(x) > 75:
            break
        curto += " - " + x
    t = titulo_pt(curto).replace(" X ", " × ").replace(" - ", " — ")
    t = " ".join(w.lower() if i and w.upper() in MINUSCULAS_DESC else w for i, w in enumerate(t.split()))
    t = re.sub(r"^Ref\. canc\.", "Ref. Canc.", t, flags=re.I)
    # nome inteiro, como o relatório; sequência longa de dígito (CPF/CNPJ colado
    # no nome do favorecido) nunca vai pro slide
    q = titulo_pt(re.sub(r"\d{6,}", "", str(quem or "")).split(" - ")[0]) if quem else ""
    return f"{t} ({q})" if q else t


# palavras que ficam em minúscula no meio da descrição (o resto segue o
# título, porque quase tudo ali é nome de animal ou de pessoa)
MINUSCULAS_DESC = PARTICULAS | {"PELO", "PELA", "PELOS", "PELAS", "QUE", "MAS", "FOI", "AQUI", "SEM",
                                "UM", "UMA", "SE", "SUA", "SEU", "FAZER", "DAR", "TINHAM", "ESTAVAM"}


# ============================================================ Plantel (S11/S12/S37)
# S11 — estoque em equinos. Regra do guia: status PLANTEL e sufixo EXATO
# 'DA PAO GRANDE' ou 'OUTRO'; variação com percentual ficava fora porque o
# animal dividido já aparece pela cota e contá-lo de novo o duplicaria.
SUFIXOS_S11 = ("DA PAO GRANDE", "OUTRO")
# O `E 100%` (100% do Eduardo) NÃO entra aqui. A mudança de 04/08/2026 que o
# incluiu vale só para o headcount da ATUALIZAÇÃO SEMANAL — confirmado pelo
# Arthur em 23/09/2026 —, e trazê-la pro comitê descolou o slide do histórico
# que o haras confere: julho saía 193 animais / R$ 18,44M contra os 189 /
# R$ 16,0M do relatório oficial da Ana. Sem o E 100%, bate na vírgula.
SUFIXOS_EXTRA_S11 = ()
_base_bi_cache = None


def base_bi():
    global _base_bi_cache
    if _base_bi_cache is None and BASE_BI.exists():
        d = pd.read_parquet(_registra("plantel consolidado (base_bi)", BASE_BI))
        d["mes"] = pd.to_datetime(d["mes_referencia"]).dt.strftime("%Y-%m")
        _base_bi_cache = d
    return _base_bi_cache


# A base guarda a categoria no singular e sem acento (EMBRIAO, GARANHAO); o
# relatório imprime no plural acentuado. Até julho/2026 a cauda virava uma linha
# "Outros"; o de agosto abre todas as categorias (onze linhas) e o haras pediu
# assim. "Outros" só sobra se passar do que a tabela comporta.
CATEGORIA_PLURAL = {
    "EMBRIAO": "Embriões", "POTRA": "Potras", "POTRO": "Potros",
    "GARANHAO": "Garanhões", "DOADORA": "Doadoras", "CASTRADO": "Castrados",
    "EGUA DE PISTA": "Éguas de Pista", "CAVALO DE PISTA": "Cavalos de Pista",
    "CAVALO": "Cavalos", "RECEPTORA": "Receptoras", "MATRIZ": "Matrizes",
    "APOSENTADO": "Aposentados", "POTRA DE PISTA": "Potras de Pista",
    "POTRO DE PISTA": "Potros de Pista",
}
CATEGORIAS_NA_FACE = 12
# A partir de agosto/2026 o relatório tira o valor médio só dos AVALIADOS
# ("N animais avaliados"). Julho foi apresentado com a média sobre todos e fica
# como foi apresentado.
MEDIO_AVALIADOS_DESDE = (2026, 8)


def _linhas_categoria(cat, total):
    """Linhas da tabela de categorias, no formato do relatório."""
    itens = list(cat.items())
    principais, cauda = itens[:CATEGORIAS_NA_FACE], itens[CATEGORIAS_NA_FACE:]
    linhas = [[CATEGORIA_PLURAL.get(_norm_nome_cat(k), str(k).title()), int(v),
               f"{v / total * 100:.0f}%"] for k, v in principais]
    resto = sum(int(v) for _, v in cauda)
    if resto:
        linhas.append(["Outros", resto, f"{resto / total * 100:.0f}%"])
    return linhas


def _norm_nome_cat(k):
    import unicodedata as _u
    return _u.normalize("NFKD", str(k)).encode("ascii", "ignore").decode().upper().strip()


def slide_estoque(m, ano):
    d = base_bi()
    if d is None:
        return pend(11, "ESTOQUE EM EQUINOS — FAZENDA PAO GRANDE", "", "bases/base_bi.parquet",
                    "rode python scripts/PGBaseBI.py")
    alvo = f"{ano}-{m:02d}"
    if alvo not in set(d["mes"]):
        ult = sorted(d["mes"].unique())[-1]
        aviso(f"base_bi vai até {ult} — S11 fica pendente nos meses seguintes")
        return pend(11, "ESTOQUE EM EQUINOS — FAZENDA PAO GRANDE", "", "bases/base_bi.parquet",
                    f"a base vai até {ult}; sem o mês {alvo}. Rode scripts/PGDataExtractor.py + PGBaseBI.py")
    x = d[(d["mes"] == alvo) & (d["status_plantel"] == "PLANTEL")
          & (d["sufixo_grupo"].isin(SUFIXOS_S11) | d["sufixo"].isin(SUFIXOS_EXTRA_S11))]
    patrim = float(x["patrimonio_proporcional"].sum())
    # Média sobre TODOS os animais do slide, não só os avaliados — é como o
    # relatório oficial calcula: julho dá R$ 366k (69,163M / 189), e dividindo
    # pelos 187 avaliados daria R$ 370k. Animal sem valor entra no denominador
    # porque ele existe no plantel; o que falta é a avaliação dele.
    medio = float(x["valor_100"].sum()) / len(x) if len(x) else 0.0
    avaliados = int((x["valor_100"].fillna(0) > 0).sum())
    if (ano, m) >= MEDIO_AVALIADOS_DESDE and avaliados:
        medio = float(x["valor_100"].sum()) / avaliados
    # O patrimônio do cartão é o saldo do Resumo Contábil liberado — o mesmo
    # número do slide de movimentação (jul/26: R$ 15.970.552,61, "R$ 16,0M").
    # A soma do parquet (15,94M) sai do cálculo por cota e não do divulgado.
    rc = resumo_movimentacao(ano, m)[0].get(m, {})
    if rc.get("saldo_fim"):
        patrim = rc["saldo_fim"]
    cat = x["categoria"].value_counts()
    # Cartões como os dela: só valor e rótulo. Quantos estão sem avaliação não
    # aparece no slide — o valor médio já é sobre todos (ver acima).
    kpis = [{"v": f"{len(x)}", "l": "Animais Ativos", "s": "", "cor": "navy", "pt": 28},
            {"v": brl_curto(patrim), "l": "Patrimônio HPG", "s": "", "cor": "ouro", "pt": 20},
            {"v": brl_curto(medio), "l": "Valor Médio", "s": "", "cor": "azul", "pt": 24}]
    est = estacao_no_estoque(ano, m, d[d["mes"] == alvo]) if (ano, m) >= ESTACAO_NO_ESTOQUE_DESDE else None
    if est:
        safra = safra_do_deck(ano, m)
        curta = f"Estação {safra[2:4]}/{safra[-2:]}"
        kpis += [{"v": str(est[0]), "l": "Garanhões na Estação", "s": curta, "cor": "ardosia", "pt": 24},
                 {"v": str(est[1]), "l": "Doadoras na Estação", "s": curta, "cor": "ardosia", "pt": 24}]
    return {"t": "estoque", "n": 11, "titulo": "ESTOQUE EM EQUINOS — FAZENDA PAO GRANDE",
            "sub": "", "kpis": kpis, "rows": _linhas_categoria(cat, len(x))}


# Estoque, desde ago/2026 (decisão do Arthur, 28/09): as categorias continuam as
# da coluna CATEGORIA do controle — são elas que somam o patrimônio — e a estação
# da safra entra em dois cartões à parte. Garanhão da estação é linha da aba
# GARANHOES com tipo de sêmen preenchido (vazio é garanhão que não é da PG).
# Doadora da estação é a do PLANEJAMENTO que no controle não é POTRA: potra que
# já serve de doadora segue contada como potra. É a conta que dá o número do
# relatório de ago/26 (8 e 7); a lista inclui garanhão e doadora que não estão
# no plantel da PG, por isso não entra na tabela de categorias.
ESTACAO_NO_ESTOQUE_DESDE = (2026, 8)


def estacao_no_estoque(ano: int, m: int, plantel_mes):
    """(garanhões, doadoras) da estação da safra do deck; None se não abrir."""
    try:
        wb = _load(_registra("estação de monta", _master_da_safra(safra_do_deck(ano, m), date(ano, m, 1))))
    except Exception as e:
        aviso(f"estoque: estação de monta não abriu ({e!r}) — cartões da estação fora do slide")
        return None
    gar = 0
    for i, r in enumerate(wb["GARANHOES"].iter_rows(values_only=True), 1):
        if i < 4 or len(r) < 4 or r[2] is None:
            continue
        n = _norm(r[2])
        tipo = _s(r[3]) or ""
        if n.startswith("TOTAL") or n in ("FRESCO", "REFRIGERADO", "CONGELADO") or tipo.startswith("#"):
            continue
        gar += bool(tipo)
    ws = wb["PLANEJAMENTO"]
    cab = [re.sub(r"\s+", "", _norm(x or "")) for x in
           next(ws.iter_rows(min_row=3, max_row=3, values_only=True))]
    c_nome = next((j for j, h in enumerate(cab) if h == "NOME"), None)
    if c_nome is None:
        return gar, 0
    base = lambda nome: re.sub(r"\s*\(.*?\)\s*", " ", _norm(nome)).strip()
    potras = {base(n) for n, c in zip(plantel_mes["nome"], plantel_mes["categoria"])
              if _norm(c) == "POTRA"}
    doadoras = set()
    for i, r in enumerate(ws.iter_rows(values_only=True), 1):
        if i < 4 or c_nome >= len(r) or not _s(r[c_nome]) or _norm(r[c_nome]).startswith("TOTAL"):
            continue
        doadoras.add(base(r[c_nome]))
    return gar, len(doadoras - potras)


MOV_LINHAS = [("saldo_ini", "Saldo Inicial"), ("compra", "(+) Compras"), ("producao", "(+) Prod. Emb."),
              ("venda", "(-) Baixa Vendas"), ("morte", "(-) Baixa Mortes"), ("doacao", "(-) Doações"),
              ("reaval", "(±) Reavaliação"), ("saiu_controle", "(-) Saiu do Controle"),
              ("saldo_fim", "Saldo Final")]


# Resumo da movimentação = a aba `Resumo Contabil` do mapa de movimentações da
# Controladoria, que é o número LIBERADO (e o que o slide da Ana reproduz na
# vírgula: julho/26 fecha em R$ 15.970.552,61). A cascata calculada
# (mov_cascata.parquet) somava também o Eduardo e saía do divulgado.
MAPA_MOV_DIR = Path(os.getenv("HPG_MAPA_MOV_DIR") or (
    r"G:\Drives compartilhados\Luxor Controladoria\Relatórios Gerenciais"
    r"\RELATORIOS - OPERAÇÃO HARAS E FAZENDA PG\Posição Equinos"
    r"\PLANTEL - Movimentações"))
MOV_ROTULOS = {"SALDO INICIAL": "saldo_ini", "(+) COMPRAS": "compras",
               "(+) PRODUCAO EMBRIOES": "producao", "(-) BAIXA VENDAS": "vendas",
               "(-) BAIXA MORTES E DOACOES": "mortes", "(+/-) REAVALIACOES": "reaval",
               "SALDO FINAL": "saldo_fim"}
MOV_LINHAS_ANA = [("saldo_ini", "Saldo Inicial"), ("compras", "(+) Compras"),
                  ("producao", "(+) Prod. Emb."), ("vendas", "(-) Baixa Vendas"),
                  ("mortes", "(-) Baixa Mortes"), ("reaval", "(+/-) Reaval."),
                  ("saldo_fim", "Saldo Final")]


def _mapa_mov(ano: int, m: int):
    """Mapa daquele fechamento ('... (Jul 2026).xlsx'); sem ele, o mais novo do ano.
    Mês fechado lê o arquivo do próprio mês: o mais novo pode ter revisado o
    passado, e o deck de julho não muda porque agosto foi publicado."""
    pasta = MAPA_MOV_DIR / str(ano)
    if not pasta.exists():
        return None
    todos = [f for f in pasta.glob("*.xlsx") if "Movimenta" in f.name and not f.name.startswith("~$")]
    do_mes = [f for f in todos if f"({ABR[m-1]} {ano})" in f.name]
    cands = do_mes or todos
    return max(cands, key=lambda f: f.stat().st_mtime) if cands else None


def _rotulo(v) -> str:
    """Rótulo de linha comparável: sem acento, caixa alta, espaço simples. O
    `_norm` do pipeline só põe em caixa alta — 'TÍTULO' não casava com 'TITULO'
    e o slide caía na cascata calculada, somando o Eduardo."""
    t = unicodedata.normalize("NFKD", str(v or "")).encode("ascii", "ignore").decode().upper()
    return " ".join(t.split())


def resumo_contabil(ano: int, m: int) -> dict:
    """{'2026-01': {saldo_ini, compras, ...}} da aba Resumo Contabil."""
    f = _mapa_mov(ano, m)
    if f is None:
        return {}
    wb = _load(_registra("resumo contábil (mapa)", f))
    aba = next((s for s in wb.sheetnames if "RESUMO" in _norm(s)), None)
    out, col_mes = {}, {}
    if aba:
        for r in wb[aba].iter_rows(values_only=True):
            rot = _rotulo(r[1]) if len(r) > 1 else ""
            if rot == "TITULO":
                for j, c in enumerate(r):
                    k = next((i + 1 for i, a in enumerate(ABR) if _rotulo(c)[:3] == _rotulo(a)), None)
                    if k and j > 1:
                        col_mes[j] = k
                continue
            campo = MOV_ROTULOS.get(rot)
            if not campo:
                continue
            for j, k in col_mes.items():
                v = r[j] if j < len(r) else None
                if isinstance(v, (int, float)):
                    out.setdefault(k, {})[campo] = float(v)
    wb.close()
    return out


# ------------------------------------------------ resumo do plantel: a aba do hub
# O fechamento do plantel é feito na aba Plantel do hub (importa o controle do
# mês, classifica cada movimentação, fecha o mês). O slide usa o que ELA apura:
# tools/resumo_plantel_hub.js roda o mesmo motor da aba sobre os dados do
# Supabase. De jan a jul/2026 o resultado é o Resumo Contábil divulgado na
# vírgula; o mapa da Controladoria fica de reserva para mês que o hub ainda não
# fechou (ou se o motor não rodar).
PLANTEL_HUB_CACHE = REPO / "_cache" / "plantel_hub"
_plantel_hub_memo: dict = {}


def resumo_plantel_hub(ano: int, m: int) -> dict:
    """{mês: {saldo_ini, compras, producao, vendas, mortes, reaval, saldo_fim}},
    só dos meses que o hub já fechou (ou classificou por inteiro)."""
    if (ano, m) in _plantel_hub_memo:
        return _plantel_hub_memo[(ano, m)]
    import subprocess
    cache = PLANTEL_HUB_CACHE / f"resumo_{ano}-{m:02d}.json"
    bruto = None
    try:
        # HPG_NODE: na Azure, o node que o deploy põe no pacote (a imagem não tem)
        p = subprocess.run([os.getenv("HPG_NODE") or "node",
                            str(REPO / "tools" / "resumo_plantel_hub.js"), f"{ano}-{m:02d}"],
                           capture_output=True, text=True, encoding="utf-8", timeout=300)
        if p.returncode == 0 and p.stdout.strip():
            bruto = json.loads(p.stdout)
            PLANTEL_HUB_CACHE.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(bruto, ensure_ascii=False), encoding="utf-8")
        else:
            print(f"  [plantel] motor do hub falhou: {(p.stderr or '').strip()[-300:]}")
    except Exception as exc:
        print(f"  [plantel] motor do hub indisponível ({exc!r}) — usando o último apurado")
    do_cache = bruto is None and cache.exists()
    if do_cache:
        bruto = json.loads(cache.read_text(encoding="utf-8"))
    out = {}
    if bruto:
        for mes, v in bruto.get("meses", {}).items():
            if int(mes[:4]) != ano:
                continue
            if not (v.get("fechado") or (v.get("total") and v.get("classificado") == v.get("total"))):
                continue
            c = v.get("causas") or {}
            out[int(mes[5:])] = {"saldo_ini": v["ini"], "compras": c.get("compra", 0.0),
                                 "producao": c.get("embriao", 0.0), "vendas": c.get("venda", 0.0),
                                 "mortes": c.get("morte", 0.0) + c.get("doacao", 0.0),
                                 "reaval": c.get("reavaliacao", 0.0), "saldo_fim": v["fim"]}
    if out:
        # a fonte é o controle que a aba importou para o último mês fechado, com a
        # data em que foi importado e a do fechamento — não o JSON que o build grava
        k = max(out)
        mes = f"{ano}-{k:02d}"
        imp, fech = _datas_plantel_hub(mes)
        partes = [f"Hub HPG › aba Plantel › {MESES[k - 1].lower()}/{ano}"]
        dia = lambda d: datetime.fromisoformat(_iso_local(d)).strftime("%d/%m/%Y")
        partes += [f"{rot} {dia(d)}" for rot, d in (("importado", imp), ("fechado", fech))
                   if _iso_local(d)]
        if do_cache:
            partes.append("último apurado (o motor não rodou nesta rodada)")
        quando = max((d for d in (_iso_local(imp), _iso_local(fech)) if d), default=None)
        _registra_remoto("resumo do plantel (aba Plantel do hub)",
                         bruto["meses"][mes].get("arquivo") or "—", " · ".join(partes), quando)
    _plantel_hub_memo[(ano, m)] = out
    return out


_datas_plantel_memo: dict = {}


def _datas_plantel_hub(mes: str):
    """(importado, fechado) do mês na aba Plantel: a data do arquivo do mês no
    bucket e a da última mudança de status. Mês fechado pela constante do módulo
    (até jul/2026) não tem linha de status, e o fechamento sai None."""
    if mes in _datas_plantel_memo:
        return _datas_plantel_memo[mes]
    imp = fech = None
    url, key = _supabase_env()
    if url:
        h = {"apikey": key, "Authorization": f"Bearer {key}"}
        try:
            r = requests.post(f"{url}/storage/v1/object/list/hpg-data", headers=h, timeout=15,
                              json={"prefix": "", "search": f"plantel.{mes}", "limit": 5})
            imp = next((o.get("updated_at") for o in r.json() if o.get("name") == f"plantel.{mes}.json"), None)
            r = requests.get(f"{url}/rest/v1/plantel_mes_status?select=fechado,em&mes=eq.{mes}",
                             headers=h, timeout=15)
            linha = (r.json() or [None])[0]
            if linha and linha.get("fechado"):
                fech = linha.get("em")
        except Exception as exc:
            print(f"  [plantel] sem data de importação/fechamento ({exc!r})")
    _datas_plantel_memo[mes] = (imp, fech)
    return imp, fech


def resumo_movimentacao(ano: int, m: int):
    """O resumo mês a mês: do hub; o mês que ele não tem sai do mapa. Devolve
    também de onde veio cada mês, para o subtítulo dizer a fonte."""
    hub = resumo_plantel_hub(ano, m)
    faltam = [k for k in range(1, m + 1) if k not in hub]
    mapa = resumo_contabil(ano, m) if faltam else {}
    rc = {k: hub[k] if k in hub else mapa[k] for k in range(1, m + 1) if k in hub or k in mapa}
    return rc, sorted(k for k in rc if k not in hub)


def slide_movimentacao(m, ano):
    mais = lambda v: ("+" if (v or 0) > 0 else "") + brl_curto(v or 0)
    rc, _ = resumo_movimentacao(ano, m)
    meses = [k for k in range(1, m + 1) if k in rc]
    if meses:
        u = rc[meses[-1]]
        mes_nome = MESES[meses[-1] - 1]
        rows = [[rot] + [rc[k].get(campo, 0.0) for k in meses] for campo, rot in MOV_LINHAS_ANA]
        ab = ABR[meses[-1] - 1]
        return {"t": "movimentacao", "n": 12, "titulo": f"RESUMO DA MOVIMENTAÇÃO DO PLANTEL — {ano}",
                "sub": "",
                # um cartão por linha da tabela (Arthur, 18/12/2026: compras e
                # reavaliação faltavam em cima — nov/26 teve R$ 608k e R$ 3,05M)
                "kpis": [{"v": mais(u.get("compras", 0)), "l": f"Compras {ab}",
                          "s": f"{mes_nome} {ano}", "cor": "ardosia"},
                         {"v": mais(u.get("producao", 0)),
                          "l": f"Produção Emb. {ab}", "s": f"{mes_nome} {ano}", "cor": "navy"},
                         {"v": brl_curto(u.get("vendas", 0)), "l": f"Baixa Vendas {ab}",
                          "s": f"{mes_nome} {ano}", "cor": "vinho"},
                         {"v": brl_curto(u.get("mortes", 0)), "l": f"Mortes/Doações {ab}",
                          "s": f"{mes_nome} {ano}", "cor": "vermelho"},
                         {"v": mais(u.get("reaval", 0)), "l": f"Reavaliação {ab}",
                          "s": f"{mes_nome} {ano}", "cor": "ouro"},
                         {"v": brl_curto(u.get("saldo_fim", 0)), "l": f"Saldo Final {ab}",
                          "s": "Haras PG", "cor": "azul"}],
                "cols": ["TÍTULO"] + [ABR[k - 1].upper() for k in meses], "rows": rows}
    f = PLANTEL_DIR / "mov_cascata.parquet"
    if not f.exists():
        return pend(12, f"RESUMO DA MOVIMENTAÇÃO DO PLANTEL — {ano}", "", f.name,
                    "rode o LxMovimentacao.py no repo LuxorMonthlyP-CRoutines")
    c = pd.read_parquet(f)
    a = c[(c["mes"] >= f"{ano}-01") & (c["mes"] <= f"{ano}-{m:02d}")].sort_values("mes")
    if a.empty:
        ult = c["mes"].max()
        return pend(12, f"RESUMO DA MOVIMENTAÇÃO DO PLANTEL — {ano}", "", f.name,
                    f"a cascata vai até {ult}; sem meses de {ano} até {ABR[m-1]}")
    cols = ["TÍTULO"] + [ABR[int(x.split("-")[1]) - 1].upper() for x in a["mes"]]
    rows = [[rot] + [a[k].tolist()[i] for i in range(len(a))] for k, rot in MOV_LINHAS]
    u = a.iloc[-1]
    return {"t": "matriz", "n": 12, "titulo": f"RESUMO DA MOVIMENTAÇÃO DO PLANTEL — {ano}",
            "sub": "",
            "kpis": [{"v": mais(u["compra"]), "l": "Compras", "s": cols[-1], "cor": "ardosia"},
                     {"v": mais(u["producao"]), "l": "Produção Emb.", "s": cols[-1], "cor": "navy"},
                     {"v": brl_curto(u["venda"]), "l": "Baixa Vendas", "s": cols[-1], "cor": "vinho"},
                     {"v": brl_curto(u["morte"] + u["doacao"]), "l": "Mortes/Doações", "s": cols[-1],
                      "cor": "vermelho"},
                     {"v": mais(u["reaval"]), "l": "Reavaliação", "s": cols[-1], "cor": "ouro"},
                     {"v": brl_curto(u["saldo_fim"]), "l": "Saldo Final", "s": "Haras PG", "cor": "azul"}],
            "cols": cols, "rows": rows}


RE_PREFIXO_DATA = re.compile(r"^(\d{6})")

# Desde nov/2026 o haras põe o MÊS DO CONTEÚDO no fim do nome, e o prefixo deixou de
# marcar o corte: '260901_PLANTEL ARRENDAMENTOS E RECEPTORAS_OUT_26.xlsx' (prefixo de
# setembro, outubro dentro), '261001_ PAO GRANDE_ESTACAO DE MONTA_2026_2027_OUT.xlsx'.
# Regra do Arthur (02/12/2026): "se é de out, usamos de out" — o sufixo manda; sem
# arquivo com o sufixo do mês, vale a regra antiga do prefixo.
RX_MES_NO_NOME = re.compile(r"_(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)(?:_(\d{2}|\d{4}))?\s*\.XLSX$", re.I)


def mes_do_nome(f, safra: str | None = None):
    """(ano, mês) do sufixo do nome, ou None. A estação não escreve o ano no fim
    ('..._2026_2027_OUT'): ago–dez é o primeiro ano da safra, jan–jul o segundo."""
    m = RX_MES_NO_NOME.search(_norm(f.name))
    if not m:
        return None
    mes = ABR.index(m.group(1).capitalize()) + 1
    if m.group(2):
        a = int(m.group(2))
        return (a if a > 99 else 2000 + a, mes)
    s = re.search(r"(20\d{2})_(20\d{2})", _norm(f.name)) or (re.search(r"(20\d{2})\D(20\d{2})", safra or ""))
    if not s:
        return None
    return (int(s.group(1)) if mes >= 8 else int(s.group(2)), mes)


def _fechamento_do_mes(ano: int, m: int):
    """CONTROLE_DE_PLANTEL do FECHAMENTO daquele mês, em qualquer pasta de estação.

    O nome traz o mês de REFERÊNCIA (`..._AGO_26.xlsx`) e o prefixo é a data em que
    o arquivo foi gerado, já no mês seguinte. Cópia de trabalho ('EDITAR ...') fica
    de fora: ela é editada durante o mês seguinte e mistura dois meses — mesma
    regra do módulo de plantel (tools/seed_plantel_hub.py)."""
    alvo = _norm(f"_{ABR[m - 1]}_")
    padrao = re.compile(re.escape(alvo) + r"(20)?" + str(ano)[2:] + r"(?!\d)")
    cands = []
    for d in _estacao_dirs():
        for f in d.glob("*CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx"):
            n = _norm(f.name)
            if f.name.startswith("~$") or "EDITAR" in n or not padrao.search(n):
                continue
            cands.append(f)
    if not cands:
        return None
    # mais recente pela data no prefixo do nome, e depois por mtime — a mesma
    # regra de escolha de versão do módulo de plantel
    return max(cands, key=lambda f: ((RE_PREFIXO_DATA.match(f.name) or [""])[0]
                                     if RE_PREFIXO_DATA.match(f.name) else "",
                                     f.stat().st_mtime))


def _receptoras_do_fechamento(ref):
    """ARRENDAMENTOS E RECEPTORAS como estava quando aquele fechamento foi gerado.

    O arquivo de receptoras não traz mês de referência no nome, só o prefixo com a
    data em que foi salvo. A âncora, então, é o prefixo do próprio fechamento: vale
    a versão mais recente que NÃO seja posterior a ele. Sem isso, o deck de um mês
    passado contaria as receptoras de hoje contra o roster daquele mês.

    None quando não há candidato anterior — aí quem chama usa o resolvedor padrão."""
    pref = RE_PREFIXO_DATA.match(ref.name) if ref else None
    if not pref:
        return None
    limite = pref.group(1)
    todos = [f for d in _estacao_dirs() for f in d.glob("*PLANTEL ARRENDAMENTOS E RECEPTORAS*.xlsx")
             if not f.name.startswith("~$") and "EDITAR" not in f.name.upper()]
    # Mês no fim do nome manda (ver RX_MES_NO_NOME): o fechamento de out/26 usa o
    # '..._RECEPTORAS_OUT_26', mesmo com prefixo 260901. Sem ele, a regra do prefixo,
    # só entre os arquivos sem mês no nome (os com outro mês são de outro mês).
    mes = mes_do_nome(ref)
    do_sufixo = [f for f in todos if mes and mes_do_nome(f) == mes]
    if do_sufixo:
        return max(do_sufixo, key=lambda f: f.stat().st_mtime)
    cands = [(mm.group(1), f) for f in todos
             if (mm := RE_PREFIXO_DATA.match(f.name)) and mm.group(1) <= limite
             and mes_do_nome(f) is None]
    if not cands:
        return None
    return max(cands)[1]


def slide_contagem(m, ano):
    """S37 — contagem por local no FECHAMENTO do mês do deck.

    Passou por três fontes. A aba CONTAGEM do CONTROLE PLANTEL não serve: é um
    retrato AO VIVO, sem dimensão de mês — o deck de JUNHO/2026 exibia 203 animais
    (a contagem de 14/08) enquanto junho fechou com 206.

    Depois veio o snapshot do fechamento SEMANAL, pegando o último do mês. Também
    não é o fechamento: o último semanal de agosto/2026 é 28/08 e agosto fechou em
    31/08 — o que entrou e saiu no 29, 30 e 31 ficava de fora, e quem cobre o fim
    de agosto é o snapshot de 04/09, que um filtro por prefixo `2026-08` nunca
    alcança. Em junho/2026 o último semanal era 26/06. Só bate com o fechamento
    quando a sexta cai no último dia do mês, o que é coincidência de calendário.

    A fonte é o CONTROLE_DE_PLANTEL do mês (o que o mapeamento do comitê já
    dizia: S11, S12 e S37 saem dele), contado pelas MESMAS regras do fechamento
    — `headcount_de` é a função do semanal, com os arquivos daquele mês no lugar
    dos de hoje. Sem o arquivo do mês, a pendência é explícita, em vez de mostrar
    o número de outro mês."""
    src = _fechamento_do_mes(ano, m)
    if src is None:
        return pend(37, "PLANTEL — PAO GRANDE, ARRENDAMENTO E SÓCIOS",
                    f"{MESES[m-1].upper()} {ano}", "CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx",
                    f"nenhum fechamento do haras para {ABR[m-1]}/{str(ano)[2:]} nas "
                    f"pastas de estação (cópia 'EDITAR' não conta: mistura dois meses)")
    _registra("contagem do fechamento", src)
    rec = _receptoras_do_fechamento(src)
    if rec is not None:
        _registra("receptoras do fechamento", rec)
    # último dia do mês do deck: override registrado DEPOIS disso não vale aqui
    # (o de 04/09/2026 não pode apagar animal do fechamento de junho). O semanal
    # não passa data e segue com todos, como sempre.
    fim_do_mes = date(ano + m // 12, m % 12 + 1, 1) - timedelta(days=1)
    try:
        hc, _ = headcount_de(src, rec, fim_do_mes)
    except Exception as e:
        return pend(37, "PLANTEL — PAO GRANDE, ARRENDAMENTO E SÓCIOS",
                    f"{MESES[m-1].upper()} {ano}", src.name, f"não consegui contar: {e}")

    det = {k: v for k, v in (hc.get("detalhe") or {}).items() if k != "TOTAL GERAL"}
    ordem = [k for k in ("FAZENDA", "ARRENDAMENTO", "CTE", "CENTRAL", "SOCIO") if k in det]
    ordem += [k for k in det if k not in ordem]
    rows = [[k.title(), int(det[k]["animais"]), int(det[k]["receptoras"]),
             int(det[k]["total"])] for k in ordem]
    total = int(hc.get("total") or sum(r[-1] for r in rows))
    kp = [{"v": f"{r[-1]}", "l": r[0].upper(),
           "s": f"{r[-1]/total*100:.0f}% do total" if total else "—"} for r in rows[:3]]
    kp.append({"v": f"{total}", "l": "TOTAL GERAL", "s": "sob responsabilidade da PG"})
    return {"t": "kpis_tabela", "n": 37, "titulo": "PLANTEL — PAO GRANDE, ARRENDAMENTO E SÓCIOS",
            "sub": "",
            "kpis": kp,
            "tabela": {"cols": ["LOCAL", "ANIMAIS", "RECEPTORAS", "TOTAL"], "rows": rows}}


# ============================================================ Estação (S16–S20)
def safra_do_deck(ano: int, m: int) -> str:
    """Safra da estação do MÊS DO DECK. A estação corre de agosto a julho (ver
    MESES_ESTACAO), então o deck de AGOSTO/2026 já é 2026/2027 e o de julho/2026
    ainda é 2025/2026.

    Vinha de SAFRA_ATUAL, que é calculado por `date.today()` (a virada de 26/27
    está cadastrada em 04/09/2026). Com isso o rótulo dependia de QUANDO o build
    rodou, não do mês do deck: o deck de agosto gerado em 20/08 saía 25/26, e
    reconstruir hoje o deck de JULHO sai 26/27."""
    return f"{ano}/{ano + 1}" if m >= 8 else f"{ano - 1}/{ano}"


def _master_da_safra(safra: str, mes: date | None = None):
    """Planilha da estação da pasta daquela safra, com o corte do MÊS do deck.

    Cada corte tem a sua cópia na pasta da safra, com a DATA DO CORTE no prefixo:
    '261001_ PAO GRANDE_ESTACAO DE MONTA.xlsx' é a posição em 01/10, ou seja, tem
    setembro inteiro; a '260901_...' só vai até agosto. O deck do mês m lê a de
    prefixo do dia 1º de m+1 (Arthur, 04/11/2026); sem ela, a de corte mais recente
    antes, com aviso. Até 03/11 o deck lia a de prefixo do PRÓPRIO mês e setembro
    saía só com agosto. Entre duas do mesmo corte, a que não é 'EDITAR'.

    `_latest_estacao_master()` devolve a pasta mais nova por mtime — é o certo pro
    semanal, que quer HOJE, e o errado pro deck de um mês passado, que pediria a
    safra antiga dentro do arquivo da safra nova. Sem a pasta da safra, cai no
    comportamento antigo em vez de quebrar o deck inteiro."""
    a, b = safra.split("/")

    def planilhas(x, y):
        for nome in (f"Estação {x}-{y}", f"Estacao {x}-{y}"):
            d = ESTACAO_MONTA_BASE / nome
            if d.is_dir():
                return [f for f in d.glob("*ESTACAO DE MONTA*.xlsx")
                        if not f.name.startswith("~$") and "PBI" not in f.name.upper()]
        return []
    proprias = planilhas(a, b)
    if mes:
        # o corte de 01/08 fica na pasta da safra ANTERIOR ('260801 ESTACAO DE
        # MONTA.xlsx', em 'Estação 2025-2026'), por isso olha as duas
        todas = proprias + planilhas(int(a) - 1, a)
        # Mês no fim do nome manda (ver RX_MES_NO_NOME): o deck de out/26 lê o
        # '..._2026_2027_OUT', não o '261101_..._NOV' que o prefixo apontava.
        do_sufixo = [f for f in todas if "EDITAR" not in f.name.upper()
                     and mes_do_nome(f, safra) == (mes.year, mes.month)]
        if do_sufixo:
            return max(do_sufixo, key=lambda f: f.stat().st_mtime)
        alvo = _mes_seguinte(date(mes.year, mes.month, 1)).strftime("%y%m")
        # na regra antiga do prefixo, arquivo marcado com OUTRO mês não entra
        ate = [(p.group(1)[:4], f) for f in todas
               if (p := RE_PREFIXO_DATA.match(f.name)) and p.group(1)[:4] <= alvo
               and mes_do_nome(f, safra) is None]
        if ate:
            ult = max(p for p, _ in ate)
            if ult != alvo:
                aviso(f"estação {safra}: sem planilha com corte em 01/{alvo[2:]}/20{alvo[:2]} "
                      f"(fechamento de {MESES[mes.month - 1].lower()}) — usando a de prefixo {ult}")
            do_mes = [f for p, f in ate if p == ult]
            fixas = [f for f in do_mes if "EDITAR" not in f.name.upper()]
            return max(fixas or do_mes, key=lambda f: f.stat().st_mtime)
    if proprias:
        return max(proprias, key=lambda f: f.stat().st_mtime)
    return _latest_estacao_master()


def _estacao_wb():
    return _load(_latest_estacao_master())


def slides_estacao(safra: str, corte: date | None = None):
    """S16 funil, S17 garanhões, S18 comparativo, S19/S20 doadoras A e B.

    A estação é da SAFRA do mês do deck, na posição do último dia do mês (`corte`).
    Definições (do guia): absorção = perda antes dos 60d; aborto = embrião
    confirmado que não nasceu; óbito = nasceu e morreu.
    """
    try:
        src = _master_da_safra(safra, corte)
        wb = _load(_registra("estação de monta", src))
    except Exception as e:
        p = pend(16, "ESTAÇÃO DE MONTA — EMBRIÕES E PRENHEZES", "", "ESTACAO DE MONTA.xlsx",
                 f"não consegui abrir: {e}")
        return [p, dict(p, n=17, titulo="ESTAÇÃO DE MONTA — GARANHÕES"),
                dict(p, n=18, titulo="ESTAÇÃO DE MONTA — COMPARATIVO COM ANOS ANTERIORES"),
                dict(p, n=19, titulo="ESTAÇÃO DE MONTA — DOADORAS TIME A"),
                dict(p, n=20, titulo="ESTAÇÃO DE MONTA — DOADORAS TIME B")]
    out = ([funil(wb, safra, corte), garanhoes(wb, safra, corte), comparativo(wb, safra, corte)]
           + doadoras(wb, safra, corte))
    wb.close()
    return out


# Aba ESTAÇÃO (0-based): 7 IA, 8 ovulação, 9 TE, 10 LAVADO, 12-15 diagnóstico de
# 15/30/45/60 dias, 16 ABORTO, 22 óbito da receptora, 35 safra.
COLS_PRENHEZ = (12, 13, 14, 15)

# O deck do mês só conta a tentativa com IA até o ÚLTIMO DIA DO MÊS (`corte`): o
# de setembro, montado em novembro, trazia as IAs de 01 e 02/10 (Arthur,
# 03/11/2026). O resultado de cada tentativa é o que está na planilha.
# `corte=None` é a planilha inteira.


def _data(v):
    if isinstance(v, datetime):
        return v.date()
    return v if isinstance(v, date) else None


def _linha_estacao(r, safra: str, corte=None) -> bool:
    """Linha da safra que é tentativa: lavado com resultado (o TOTAL DE LAVADOS
    da aba GARANHOES) e IA até o corte.

    O haras deixa a próxima linha numerada com a safra e, na 26/27, lança também
    a cruza PLANEJADA (doadora e garanhão, sem data nem lavado). Em nov/2026 eram
    quatro (Nasdaq, Natureza, Loucura e Nina), que entravam como tentativa: 15 em
    vez de 11, e a recuperação caía de 100% para 73%."""
    if not (r[0] is not None and len(r) >= 36 and _s(r[35]) == safra and _norm(r[10])):
        return False
    return _ia_ate(r, corte)


def _ia_ate(r, corte) -> bool:
    """IA (ou, sem ela, ovulação ou TE) até o corte. Sem corte ou sem data, sim."""
    d = _data(r[7]) or _data(r[8]) or _data(r[9])
    return corte is None or d is None or d <= corte


def _prenhez(r) -> dict:
    """Situação do embrião de uma linha da ESTAÇÃO.

    `lavado`: lavado positivo.
    `etapas`: quantos diagnósticos (15/30/45/60 dias) ele já passou. Célula vazia
    é diagnóstico que ainda não aconteceu, não aprovação. Até nov/2026 o vazio
    contava como '+', e na safra em curso todo embrião de 15 dias aparecia em 30,
    45 e 60 (a 26/27 saía 11/11/11/11 em vez de 11/9/8/7). Etapa pulada com '+'
    depois conta. Nas safras encerradas dá o mesmo número de antes, porque lá todo
    diagnóstico foi lançado.
    `confirmado`: passou do diagnóstico de 60 dias sem nenhum resultado diferente
    de '+', sem aborto e sem óbito da receptora. Embrião de 15, 30 ou 45 dias
    ainda não é confirmado (Arthur, 03/11/2026). Nas safras encerradas todos
    chegaram aos 60 dias, e o número é o TOTAL EMBRIÕES do PLANEJAMENTO (na 25/26
    bateu doadora a doadora, 56 a 56) e o da aba COMPARATIVO."""
    if _norm(r[10]) != "+":
        return {"lavado": False, "etapas": 0, "aborto": False, "confirmado": False}
    st = [_norm(r[j]) for j in COLS_PRENHEZ]
    perda = [s not in ("+", "") for s in st]
    etapas = 0
    for k in range(len(st)):
        if any(perda[:k + 1]) or "+" not in st[k:]:
            break
        etapas += 1
    # aborto conta depois de confirmado aos 60 dias (perda antes disso é o '-'
    # numa das etapas); é o "(−) Abortos  >60 dias confirmados" do funil
    sessenta = etapas == len(st) and not any(perda)
    aborto = sessenta and _norm(r[16]) == "SIM"
    obito = r[22] is not None
    return {"lavado": True, "etapas": etapas, "aborto": aborto,
            "confirmado": sessenta and not aborto and not obito}


def funil(wb, safra, corte=None):
    """S16 — funil da aba ESTAÇÃO, com as regras de `_linha_estacao` e `_prenhez`.
    O funil é encadeado: só chega em 30d quem passou em 15d, e assim por diante."""
    ws = wb["ESTAÇÃO"]
    tent = lav = ab = conf = 0
    etapa = [0] * len(COLS_PRENHEZ)
    for i, r in enumerate(ws.iter_rows(values_only=True), 1):
        if i < 3 or not _linha_estacao(r, safra, corte):
            continue
        tent += 1
        p = _prenhez(r)
        if not p["lavado"]:
            continue
        lav += 1
        for k in range(p["etapas"]):
            etapa[k] += 1
        ab += p["aborto"]
        conf += p["confirmado"]
    p15, p30, p45, p60 = etapa
    ref = lambda v: f"{v/lav*100:.0f}% dos lavados" if lav else "—"
    curta = f"{safra[2:4]}/{safra[-2:]}"
    taxa = f"{lav/tent*100:.0f}%" if tent else "—"
    return {"t": "funil", "n": 16, "titulo": f"ESTAÇÃO DE MONTA {safra} — EMBRIÕES E PRENHEZES",
            "sub": "" if tent else "sem tentativas na safra",
            "kpis": [{"v": str(conf), "l": "EMBRIÕES CONF.", "s": f"Estação {curta}", "cor": "navy"},
                     {"v": str(lav), "l": "LAVADOS +", "s": f"{taxa} de positivos", "cor": "azul"},
                     {"v": taxa, "l": "TAXA RECUP.", "s": curta, "cor": "ouro"},
                     {"v": str(ab), "l": "ABORTOS", "s": "Confirmados >60d", "cor": "vinho"}],
            "cab": f"FUNIL DE PRENHEZ — ESTAÇÃO {curta}",
            "rows": [["Tentativas", tent, "100%"],
                     ["Lavados (+)", lav, taxa],
                     ["Prenhez 15d", p15, ref(p15)], ["Prenhez 30d", p30, ref(p30)],
                     ["Prenhez 45d", p45, ref(p45)], ["Prenhez 60d", p60, ref(p60)],
                     ["(−) Abortos", ab, ">60 dias confirmados"],
                     ["Confirmados", conf, ref(conf)]]}


GARANHOES_TODOS_DESDE = "2026/2027"


def garanhoes(wb, safra, corte=None):
    """S17 — aba GARANHOES: 3 garanhão, 4 tipo de sêmen, 5 total lavados,
    6 lavados positivos, 7 %, 8 embriões confirmados, 9 prenhez, 10 aborto,
    11 total confirmados."""
    ws = wb["GARANHOES"]
    # no fim da aba há um bloco de legenda com os tipos de sêmen — ele entrava na
    # lista como se fosse garanhão ("Fresco", "Refrigerado", "Congelado"). O
    # bloco guarda também a REFERÊNCIA de cada tipo (coluna D: 60% refrigerado,
    # 69% fresco), que é o "ref.:" dos cartões do relatório.
    LEGENDA = {"FRESCO", "REFRIGERADO", "CONGELADO", "TIPO DE SEMEN", "TIPO DE SÊMEN"}
    aba = {}
    for i, r in enumerate(ws.iter_rows(values_only=True), 1):
        if i < 4 or len(r) < 11 or r[2] is None:
            continue
        nome = _s(r[2])
        n = _norm(r[2])
        if not nome or n.startswith("TOTAL") or n in LEGENDA:
            continue
        aba[_chave_garanhao(n)] = {"nome": nome_animal(nome, curto=False), "t": (_s(r[3]) or "")[:1].upper(),
                                   "lav": int(_to_num(r[4]) or 0), "pos": int(_to_num(r[5]) or 0),
                                   "conf": int(_to_num(r[10]) or 0)}
    est = _garanhoes_da_estacao(wb, safra, corte)
    if safra >= GARANHOES_TODOS_DESDE:
        # Da 26/27 em diante a aba dá a LISTA e o tipo de sêmen, e a conta vem da
        # ESTAÇÃO. A aba é mantida à mão: em nov/2026 contava a cruza planejada como
        # lavado negativo (Xodó com 4 lavados e 2 positivos, Favorito e Figo com
        # 1 e 0) e deixava zerado o Legítimo, que tem um lavado positivo. O Damasco
        # teve uma tentativa, não está no planejamento e não entra (Arthur, 13/10/2026).
        for k, x in aba.items():
            d = est.get(_par_garanhao(k, est)) or {}
            x.update(lav=d.get("lav", 0), pos=d.get("pos", 0), conf=d.get("conf", 0))
            if d:
                # o nome vem da ESTAÇÃO: a aba escreve só 'LEGITIMO' e 'MAJESTOSO'
                x["nome"] = nome_animal(d["nome"], curto=False)
    else:
        # Até a 25/26, a aba esquecia garanhão: faltavam Latino, Esteio e
        # Invencível, que o relatório trouxe da aba ESTAÇÃO. Quem teve tentativa na
        # safra e não está na aba entra com a conta da ESTAÇÃO.
        for k, d in est.items():
            if k in aba and aba[k]["lav"] or not d["lav"]:
                continue
            base = aba.get(k, {"t": ""})
            # o nome vem da ESTAÇÃO junto com os números (a aba grafa 'MARADA')
            aba[k] = {**base, "nome": nome_animal(d["nome"], curto=False),
                      "lav": d["lav"], "pos": d["pos"], "conf": d["conf"]}
    # Da safra 26/27 em diante todos os garanhões da aba entram, com zero quando
    # não tiveram tentativa — o relatório lista os garanhões da estação, não só
    # quem trabalhou (pedido do Arthur, 28/09). A 25/26 fica como foi apresentada.
    rows = [x for x in aba.values() if x["lav"] or safra >= GARANHOES_TODOS_DESDE]
    for x in rows:
        if not x["t"]:
            x["t"] = TIPO_SEMEN.get(_chave_garanhao(_norm(x["nome"])), "")
    rows.sort(key=lambda x: (-x["conf"], -x["lav"], x["nome"]))
    tent = sum(x["lav"] for x in rows)
    pos = sum(x["pos"] for x in rows)
    conf = sum(x["conf"] for x in rows)
    por_tipo = {}
    for x in rows:
        if x["t"]:
            a, b = por_tipo.get(x["t"], (0, 0))
            por_tipo[x["t"]] = (a + x["pos"], b + x["lav"])
    nome_tipo = {"R": "REFRIGERADO", "C": "CONGELADO", "F": "FRESCO"}
    cores = {"R": "navy", "C": "azul", "F": "ardosia"}
    # os três cartões sempre, na ordem do relatório; tipo sem tentativa na safra
    # sai com traço, não com um percentual que não existe
    kpis = [{"v": f"{por_tipo[k][0]/por_tipo[k][1]*100:.0f}%" if por_tipo.get(k, (0, 0))[1] else "—",
             "l": nome_tipo[k], "cor": cores[k], "s": REF_SEMEN[k]} for k in ("R", "C", "F")]
    fun = funil(wb, safra, corte)
    tent_s, lav_s = fun["rows"][0][1], fun["rows"][1][1]
    return {"t": "garanhoes", "n": 17, "titulo": f"ESTAÇÃO DE MONTA {safra} — GARANHÕES",
            "sub": (f"{tent_s} tentativas  ·  {lav_s} lavados positivos "
                    f"({lav_s/tent_s*100:.0f}%)  ·  {fun['rows'][-1][1]} embriões confirmados"
                    if tent_s else f"{tent} lavados  ·  {conf} embriões confirmados"),
            "kpis": kpis, "rows": rows}


# Referência de aproveitamento por tipo de sêmen, como o relatório imprime em
# cada cartão. Não sai de planilha: a coluna que a trazia na aba GARANHOES sumiu
# na cópia de 01/08/2026 (ficou só a taxa realizada).
REF_SEMEN = {"R": "ref.: 60%", "C": "ref.: 50-60%", "F": "ref.: 70%"}
# Tipo de sêmen de garanhão que não está na aba GARANHOES da safra (a aba é
# mantida à mão). Os tipos são os que o relatório de jul/2026 atribui a eles;
# a aba 26/27 confirma Latino (fresco) e Xodó (congelado).
TIPO_SEMEN = {"LATINO PAO GRANDE": "F", "DAMASCO PAO GRANDE": "F", "XODO PORTEIRA AZUL": "C", "ESTEIO TRES CORACOES": "C",
              "INVENCIVEL LUA PRATA": "C", "ENCANTADO AGROTEXAS": "C", "ATREVIDO MORADA NOVA": "R",
              "FUTURO MYLA": "C"}


def _chave_garanhao(n: str) -> str:
    """Chave de nome de garanhão entre as abas: a mesma égua aparece como
    'FAVACHO ALCATÉIA' numa e 'FAVACHO ALCATEIA' noutra, 'ESTEIO TRES CORAÇÕES'
    e 'ESTEIO DE TRES CORACOES', 'MARADA'/'MORADA'. Tira acento e partícula."""
    s = unicodedata.normalize("NFKD", str(n)).encode("ascii", "ignore").decode().upper()
    s = s.replace("MARADA", "MORADA")
    return " ".join(p for p in re.findall(r"[A-Z0-9]+", s) if p not in PARTICULAS)


def _par_garanhao(k: str, est: dict):
    """Chave da ESTAÇÃO para o garanhão `k` da aba GARANHOES. A aba encurta o
    nome ('LEGITIMO', 'MAJESTOSO') e a ESTAÇÃO escreve inteiro ('LEGITIMO ELFAR'):
    vale a chave igual ou, sem ela, a única em que um nome é começo do outro."""
    if k in est:
        return k
    a = k.split()
    cands = [e for e in est if (b := e.split())[:len(a)] == a or a[:len(b)] == b]
    return cands[0] if len(cands) == 1 else None


def _garanhoes_da_estacao(wb, safra: str, corte=None) -> dict:
    """Tentativas, lavados + e confirmados por garanhão, pela aba ESTAÇÃO — com as
    mesmas regras do funil (`_linha_estacao`, `_prenhez`)."""
    out = {}
    ws = wb["ESTAÇÃO"]
    for i, r in enumerate(ws.iter_rows(values_only=True), 1):
        if i < 3 or not _linha_estacao(r, safra, corte) or not r[3]:
            continue
        k = _chave_garanhao(_norm(r[3]))
        d = out.setdefault(k, {"nome": _s(r[3]), "lav": 0, "pos": 0, "conf": 0})
        d["lav"] += 1
        p = _prenhez(r)
        d["pos"] += p["lavado"]
        d["conf"] += p["confirmado"]
    return out


# Mês da estação de monta: começa em agosto e fecha em julho.
MESES_ESTACAO = [8, 9, 10, 11, 12, 1, 2, 3, 4, 5, 6, 7]
# Meta atingida das safras já fechadas, como o relatório oficial de jul/2026
# publicou. A meta de uma safra vive no PLANEJAMENTO do master DELA, e os
# masters antigos (formato CONTROLE_DOADORAS) não têm essa aba — então o número
# não é recalculável e fica registrado aqui, com a fonte.
META_PCT_OFICIAL = {"2022/2023": 0.71, "2023/2024": 0.75, "2024/2025": 0.89}


def _stats_safra_estacao(ws, safra_alvo=None, corte=None) -> dict:
    """Por safra, da aba ESTAÇÃO (formato novo): confirmados por MÊS DA IA —
    que é como o relatório data o embrião (24/25 bate mês a mês) —, total e
    doadoras distintas com embrião confirmado."""
    por = {}
    for i, r in enumerate(ws.iter_rows(values_only=True), 1):
        if i < 3 or r[0] is None or len(r) < 36:
            continue
        sf = _s(r[35])
        if not sf or "/" not in sf or (safra_alvo and sf != safra_alvo):
            continue
        d = por.setdefault(sf, {"meses": {}, "conf": 0, "doad": set()})
        # receptora que morreu depois (col 22) leva o embrião junto — a aba
        # COMPARATIVO da planilha desconta, e só assim a 22/23 fecha em 89
        if not _prenhez(r)["confirmado"] or not _ia_ate(r, corte):
            continue
        d["conf"] += 1
        # a mesma doadora vem grafada de dois jeitos na safra ('JUSTIÇA' e
        # 'JUSTICA'): pela grafia, a 26/27 contava 8 doadoras em vez de 7
        d["doad"].add(_chave_garanhao(_norm(r[2])))
        ia = r[7]
        if hasattr(ia, "month"):
            d["meses"][ia.month] = d["meses"].get(ia.month, 0) + 1
    return por


def _stats_safra_antiga(safra: str):
    """Safra anterior à reorganização da planilha: o master da pasta DELA, aba
    CONTROLE_DOADORAS (10 lavado, 15 15D, 16-18 30/45/60D, 23 data do aborto,
    45 safra)."""
    a, b = safra.split("/")
    pasta = ESTACAO_MONTA_BASE / f"Estação {a}-{b}"
    if not pasta.is_dir():
        return None
    cands = [f for f in pasta.glob("*ESTACAO DE MONTA*.xlsx")
             if not f.name.startswith("~$") and "PBI" not in f.name.upper()]
    if not cands:
        return None
    f = max(cands, key=lambda x: (RE_PREFIXO_DATA.match(x.name).group(1)
                                  if RE_PREFIXO_DATA.match(x.name) else "", x.stat().st_mtime))
    try:
        wb = _load(_registra(f"estação {safra}", f))
    except Exception:
        return None
    if "CONTROLE_DOADORAS" not in wb.sheetnames:
        wb.close()
        return None
    d = {"meses": {}, "conf": 0, "doad": set()}
    for i, r in enumerate(wb["CONTROLE_DOADORAS"].iter_rows(values_only=True), 1):
        if i < 6 or r[0] is None or len(r) < 46 or _s(r[45]) != safra:
            continue
        if _norm(r[10]) != "+" or _norm(r[15]) != "+":
            continue
        # 23 data do aborto, 24 óbito da receptora: os dois tiram o embrião
        if any(_norm(r[j]) not in ("+", "") for j in (16, 17, 18)) or r[23] is not None or r[24] is not None:
            continue
        d["conf"] += 1
        d["doad"].add(_norm(r[2]))
        if hasattr(r[7], "month"):
            d["meses"][r[7].month] = d["meses"].get(r[7].month, 0) + 1
    wb.close()
    return d


def _meta_safra(safra: str, mes: date | None = None):
    """Meta total de embriões do PLANEJAMENTO do master da safra (a célula B1 diz
    de que safra é a aba). None quando não há."""
    try:
        wb = _load(_master_da_safra(safra, mes))
    except Exception:
        return None
    try:
        ws = wb["PLANEJAMENTO"]
        if _s(next(ws.iter_rows(min_row=1, max_row=1, values_only=True))[1]) != safra:
            return None
        cab = [re.sub(r"\s+", "", _norm(x or "")) for x in
               next(ws.iter_rows(min_row=3, max_row=3, values_only=True))]
        c_nome = next((j for j, h in enumerate(cab) if h == "NOME"), None)
        c_meta = next((j for j, h in enumerate(cab) if h == "METATOTAL"), None)
        if c_nome is None or c_meta is None:
            return None
        tot = 0
        for r in ws.iter_rows(min_row=4, values_only=True):
            if c_nome < len(r) and r[c_nome] and _s(r[c_nome]) and c_meta < len(r):
                tot += _to_num(r[c_meta]) or 0
        return tot or None
    finally:
        wb.close()


COMPARATIVO_5_DESDE = "2026/2027"
# Safra encerrada não é recalculada (decisão do Arthur, 30/09/2026): vale o número
# que o relatório do haras apresentou, e só a safra em curso sai da planilha.
# Recalcular o passado dava outro número a cada correção da planilha (aborto
# lançado depois, nome unificado). Os números ficam em bases/ (fora do Git, é dado
# do haras); sem o arquivo, as encerradas voltam a ser calculadas, com aviso.
COMPARATIVO_FECHADO = REPO / "bases" / "comparativo_fechado.json"


def _comparativo_fechado() -> dict:
    if not COMPARATIVO_FECHADO.exists():
        aviso("bases/comparativo_fechado.json não existe — safras encerradas do comparativo calculadas da planilha")
        return {}
    _registra("comparativo das safras encerradas", COMPARATIVO_FECHADO)
    return json.loads(COMPARATIVO_FECHADO.read_text(encoding="utf-8")).get("safras") or {}


def comparativo(wb, safra: str, corte=None):
    """S18 — as quatro últimas safras (cinco, da 26/27 em diante). Safra encerrada
    vem de bases/comparativo_fechado.json; a do deck é calculada: confirmados por
    mês da IA, com a meta atingida embaixo. A aba COMPARATIVO da planilha está
    congelada em 20/21–23/24 e não serve; a aba ESTAÇÃO tem a safra de cada embrião."""
    ini = int(safra[:4])
    # da safra 26/27 em diante são cinco (pedido do Arthur, 30/09: a 22/23 também)
    n = 5 if safra >= COMPARATIVO_5_DESDE else 4
    safras = [f"{a}/{a + 1}" for a in range(ini - n + 1, ini + 1)]
    novas = _stats_safra_estacao(wb["ESTAÇÃO"], corte=corte)
    fechadas = _comparativo_fechado()
    blocos = []
    for sf in safras:
        curta = f"{sf[2:4]}/{sf[-2:]}"
        f = fechadas.get(sf) if sf < safra else None
        if f:
            blocos.append({"rotulo": f"{curta}  ({f['emb']} emb / {f['doad']} doad)", "curta": curta,
                           "atual": False, "total": f["total"], "meses": f["meses"], "meta": f"Meta: {f['meta']}"})
            continue
        d = novas.get(sf) or _stats_safra_antiga(sf)
        if not d:
            continue
        meta = _meta_safra(sf, corte if sf == safra else None)
        pct_meta = (d["conf"] / meta) if meta else META_PCT_OFICIAL.get(sf)
        blocos.append({"rotulo": f"{curta}  ({d['conf']} emb / {len(d['doad'])} doad)",
                       "curta": curta, "atual": sf == safra, "total": d["conf"],
                       "meses": [d["meses"].get(mm) for mm in MESES_ESTACAO],
                       "meta": f"Meta: {pct_meta*100:.0f}%" if pct_meta is not None else "Meta: —"})
    if not blocos:
        return pend(18, "ESTAÇÃO DE MONTA — COMPARATIVO COM ANOS ANTERIORES", "",
                    "ESTACAO DE MONTA.xlsx, aba ESTAÇÃO", "nenhuma safra encontrada na coluna ESTAÇÃO")
    return {"t": "comparativo", "n": 18, "titulo": "ESTAÇÃO DE MONTA — COMPARATIVO COM ANOS ANTERIORES",
            "sub": "",
            "meses": [ABR[mm - 1] for mm in MESES_ESTACAO], "safras": blocos}


def doadoras(wb, safra, corte=None):
    """S19/S20 — meta × realizado por doadora. Lista, time e meta vêm do
    PLANEJAMENTO (NOME, TIME, META TOTAL); o realizado é o embrião confirmado da
    aba ESTAÇÃO (`_prenhez`). O TOTAL EMBRIÕES do PLANEJAMENTO é o mesmo número
    (na 25/26 bateu doadora a doadora, 56 a 56), mas é mantido à mão e na 26/27
    parou: em nov/2026 dava 1 embrião contra 11 da ESTAÇÃO. Colunas pelo
    CABEÇALHO (linha 3): na safra 2026/2027 o haras reorganizou a aba — saíram
    CATEGORIA, LOCAL e TIME, e META andou duas colunas. Com índice fixo o slide de
    agosto saía vazio.

    Time: o do PLANEJAMENTO; doadora sem time lá (Música, em 25/26) usa o da aba
    REC. EMBR., que é como o relatório a classificou. A META do time soma só quem
    tem o time no PLANEJAMENTO — é o número que o relatório imprime (Time B: 42).
    Sem coluna TIME na safra, sai um slide só, sem inventar divisão."""
    ws = wb["PLANEJAMENTO"]
    # o cabeçalho tem quebra de linha dentro da célula ('META' + quebra + 'TOTAL'):
    # compara sem nenhum espaço em branco, senão nenhuma coluna casa e o slide
    # sai vazio — foi o DOADORAS em branco do deck de agosto
    cab = [re.sub(r"\s+", "", _norm(x or "")) for x in
           next(ws.iter_rows(min_row=3, max_row=3, values_only=True))]

    def _col(*nomes):
        for j, h in enumerate(cab):
            if any(h == re.sub(r"\s+", "", _norm(n)) for n in nomes):
                return j
        return None
    c_nome, c_time = _col("NOME"), _col("TIME")
    c_meta = _col("META TOTAL", "META  TOTAL")
    if c_nome is None or c_meta is None:
        aviso(f"PLANEJAMENTO sem NOME/META TOTAL no cabeçalho ({safra}) — S19/S20 pendentes")
        return [pend(19, f"ESTAÇÃO DE MONTA {safra} — DOADORAS", "", "ESTACAO DE MONTA.xlsx",
                     "a aba PLANEJAMENTO mudou de layout e não achei as colunas")]
    # Por doadora, da ESTAÇÃO: [tentativas, lavados +, prenhez 15d, confirmados].
    # A chave ignora acento e partícula: a mesma égua vem 'JUSTIÇA' e 'JUSTICA',
    # 'NINA DO ATLANTICO SUL' e 'NINA ATLANTICO SUL' entre as abas.
    chave = lambda n: _chave_garanhao(_norm(n))
    da_estacao = {}
    for i, r in enumerate(wb["ESTAÇÃO"].iter_rows(values_only=True), 1):
        if i < 3 or not _linha_estacao(r, safra, corte) or not r[2]:
            continue
        x = da_estacao.setdefault(chave(r[2]), [0, 0, 0, 0])
        x[0] += 1
        p = _prenhez(r)
        if p["lavado"]:
            x[1] += 1
            x[2] += p["etapas"] > 0
            x[3] += p["confirmado"]
    time_rec = {}
    for i, r in enumerate(wb["REC. EMBR."].iter_rows(values_only=True), 1):
        if i >= 3 and len(r) > 3 and r[2] and c_time is not None:
            t = _norm(r[3])
            if t in ("A", "B"):
                time_rec[chave(r[2])] = t
    vistos, linhas = set(), []
    for i, r in enumerate(ws.iter_rows(values_only=True), 1):
        if i < 4 or c_nome >= len(r) or r[c_nome] is None:
            continue
        nome = _s(r[c_nome])
        if not nome or _norm(nome).startswith("TOTAL"):
            continue
        k = chave(nome)
        meta = int(_to_num(r[c_meta]) or 0) if c_meta < len(r) else 0
        real = da_estacao.get(k, [0, 0, 0, 0])[3]
        # a planilha repete doadora (Charmosa aparece como PG e como sócio) e traz
        # linha sem meta nem embrião — nenhuma das duas é doadora a acompanhar
        if k in vistos or (not meta and not real):
            continue
        vistos.add(k)
        t_plan = _norm(r[c_time]) if c_time is not None and c_time < len(r) and r[c_time] else ""
        t = t_plan or time_rec.get(k, "")
        linhas.append({"nome": nome_animal(nome), "chave": k, "meta": meta, "real": real,
                       "time": t if c_time is not None else "",
                       "conta_meta": bool(t_plan) or c_time is None, "ordem": i})
    fora = sorted(k for k, x in da_estacao.items() if x[3] and k not in vistos)
    if fora:
        aviso(f"doadoras {safra}: embrião confirmado de doadora fora do PLANEJAMENTO — {', '.join(fora)}")
    # taxa de recuperação e prenhez do time, pela aba ESTAÇÃO (mesmo funil do S16)
    taxas = {}
    for l in linhas:
        x = taxas.setdefault(l["time"], [0, 0, 0])
        for j, v in enumerate(da_estacao.get(l["chave"], [0, 0, 0, 0])[:3]):
            x[j] += v
    times = ["A", "B"] if c_time is not None else [""]
    out = []
    for t in times:
        rows = [l for l in linhas if l["time"] == t]
        if not rows:
            continue
        # com embrião primeiro, do maior realizado pro menor; os zerados depois,
        # na ordem da planilha
        rows.sort(key=lambda l: (0, -l["real"], l["ordem"]) if l["real"] else (1, 0, l["ordem"]))
        meta = sum(l["meta"] for l in rows if l["conta_meta"])
        real = sum(l["real"] for l in rows)
        tent, lav, p15 = taxas.get(t, [0, 0, 0])
        partes = [f"Meta: {meta} embriões", f"Realizado: {real} embriões"]
        if tent:
            partes.append(f"Rec. Embrionária: {lav/tent*100:.0f}%")
        if lav:
            partes.append(f"Prenhez: {p15/lav*100:.0f}%")
        out.append({"t": "doadoras", "n": 20 if t == "B" else 19,
                    "titulo": (f"ESTAÇÃO DE MONTA {safra} — DOADORAS TIME {t}" if t
                               else f"ESTAÇÃO DE MONTA {safra} — DOADORAS"),
                    "sub": "  ·  ".join(partes),
                    "rows": [{"nome": l["nome"], "meta": l["meta"], "real": l["real"]} for l in rows]})
    return out or [pend(19, f"ESTAÇÃO DE MONTA {safra} — DOADORAS", "", "ESTACAO DE MONTA.xlsx",
                        "o PLANEJAMENTO da safra não tem doadora com meta")]


# ========================================================= Coberturas (S21)
# O guia chama de "COBERTURAS_CAVALOS_FORA.xlsx"; no Drive o arquivo é
# REPRODUÇÃO/COBERTURAS - CAVALOS DE FORA NÃO USADAS.xlsx.
COBERTURAS = None            # resolvido em tempo de execução (ver _coberturas_path)
# Excluídos por decisão do haras (constam no guia).
COBERTURAS_FORA = ("TRILHO DA ZIZICA", "QUANTUM DE ALCATEIA")


def _coberturas_path():
    from _pg_common import DRIVE_ROOT
    p = DRIVE_ROOT / "REPRODUÇÃO" / "COBERTURAS - CAVALOS DE FORA NÃO USADAS.xlsx"
    return p if p.exists() else None


def slide_coberturas(safra):
    """S21 — aba Planilha2: 2 garanhão, 3 qtd comprada, 4 utilizadas, 5 saldo.
    A Planilha1 é o log de compra (uma linha por negócio); a Planilha2 é o
    consolidado por garanhão, que é o que o slide mostra."""
    f = _coberturas_path()
    if f is None:
        return pend(21, f"ESTAÇÃO DE MONTA {safra} — COBERTURAS DISPONÍVEIS",
                    "Saldo por garanhão de fora",
                    "REPRODUÇÃO/COBERTURAS - CAVALOS DE FORA NÃO USADAS.xlsx",
                    "arquivo não encontrado no Drive")
    wb = _load(_registra("coberturas de fora", f))
    ws = wb["Planilha2"]
    rows = []
    for i, r in enumerate(ws.iter_rows(values_only=True), 1):
        if i < 3 or len(r) < 5 or r[1] is None:
            continue
        n = _norm(r[1])
        # abaixo de 'ARQUIVO MORTO' a aba guarda os garanhões encerrados, com o
        # próprio cabeçalho repetido — entravam no slide como se fossem linhas
        if n.startswith("ARQUIVO MORTO"):
            break
        if not n or n.startswith("TOTAL") or n in COBERTURAS_FORA or n in ("GARANHAO", "GARANHÃO"):
            continue
        saldo = int(_to_num(r[4]) or 0)
        if saldo > 0:
            rows.append({"nome": titulo_pt(r[1]), "saldo": saldo})
    wb.close()
    # do maior saldo pro menor; no empate, a ordem da planilha (sort estável)
    rows.sort(key=lambda x: -x["saldo"])
    return {"t": "coberturas", "n": 21,
            "titulo": f"ESTAÇÃO DE MONTA {safra} — COBERTURAS DISPONÍVEIS",
            "sub": "",
            "rows": rows}


# ====================================================== Inadimplência (S31)
# Fonte: as fotos mensais que o ControleInadimplencia.py arquiva em
# output_pbi/historico (uma por data de referência, com a carteira inteira).
# A saída "viva" (indicadores_kpi.xlsx) é sobrescrita a cada rodada e não serve
# pra mês fechado: regerar o deck de agosto em 18/09 trocava a posição de 31/08
# pela de setembro. O slide só mostra agregados — nenhum nome de devedor sai daqui.
INAD_DIR = Path(os.getenv("HPG_INAD_DIR") or r"C:/Users/Arthur/repos/controle-de-inadimplencia/output_pbi")


INAD_HIST = INAD_DIR / "historico"
# Até julho/2026 o print do relatório era o painel filtrado na carteira da
# Carla (jul/26 bate na vírgula com ele). O de agosto é o painel como o dash do
# hub P&C mostra — a carteira CAR inteira, que é o que o ControleInadimplencia
# grava em indicadores_kpi_historico.xlsx.
INAD_CARTEIRA = "Carla"
INAD_CARTEIRA_ATE = (2026, 7)
INAD_KPI_HIST = INAD_HIST / "indicadores_kpi_historico.xlsx"
STATUS_VENCIDO = ("Aberto vencido", "Aberto parcialmente")


def _inad_foto(data_ref: date):
    """Foto da carteira na data (historico/fato_titulos_AAAA-MM-DD.parquet)."""
    f = INAD_HIST / f"fato_titulos_{data_ref.isoformat()}.parquet"
    return f if f.exists() else None


def _inad_kpis(f: Path, carteira=None) -> dict:
    """Os seis cartões e a quebra por ano, com a MESMA regra do dashboard de
    conferência (ControleInadimplencia.py, computeKPIs/aggregateByYear): título
    vencido = status vencido/parcial E mais de 7 dias; Ação Judicial, Não
    Entregues e Inadimplentes são a quebra dos vencidos; o resto é A Vencer."""
    d = pd.read_parquet(f)
    d = d[d["tipo_conta"] == "CAR"]
    if carteira:
        d = d[d["carteira"] == carteira]
    venc = d["status_vencimento"].astype(str).str.strip().isin(STATUS_VENCIDO) & (d["dias_atraso"] > 7)
    cat = d["categoria"].astype(str)
    k = {"total": float(d["vl_em_aberto"].sum()),
         "venc": float(d.loc[venc, "vl_em_aberto"].sum()),
         "aj": float(d.loc[venc & (cat == "ACAO JUDICIAL"), "vl_em_aberto"].sum()),
         "ne": float(d.loc[venc & (cat == "NAO ENTREGUES"), "vl_em_aberto"].sum()),
         "clientes": int(d["nome_pessoa"].nunique()),
         "clientes_venc": int(d.loc[venc, "nome_pessoa"].nunique())}
    k["inad"] = k["venc"] - k["aj"] - k["ne"]
    k["avencer"] = k["total"] - k["venc"]
    anos = []
    for ano_e, g in d.groupby("ano_emissao"):
        if pd.isna(ano_e) or not g["vl_em_aberto"].sum():
            continue
        v = venc.loc[g.index]
        c = cat.loc[g.index]
        tot = float(g["vl_em_aberto"].sum())
        vv = float(g.loc[v, "vl_em_aberto"].sum())
        aj = float(g.loc[v & (c == "ACAO JUDICIAL"), "vl_em_aberto"].sum())
        ne = float(g.loc[v & (c == "NAO ENTREGUES"), "vl_em_aberto"].sum())
        anos.append({"ano": int(ano_e), "venc": vv / tot, "inad": (vv - aj - ne) / tot,
                     "aj": aj / tot, "ne": ne / tot})
    k["anos"] = anos
    return k


def _confere_kpi_dash(dia: date, k: dict):
    """O cartão tem de ser o número do dash: o histórico de KPIs que o próprio
    ControleInadimplencia grava. Diferença aqui é regra divergindo — avisa."""
    if not INAD_KPI_HIST.exists():
        return
    try:
        h = pd.read_excel(_registra("inadimplência (KPI do dash)", INAD_KPI_HIST))
        h = h[pd.to_datetime(h["data_referencia"]).dt.date == dia]
        if h.empty:
            return
        r = h.iloc[0]
        pares = [("total", "total_em_aberto"), ("venc", "total_vencido_apos_7_dias"),
                 ("avencer", "total_a_vencer"), ("aj", "acao_judicial"), ("ne", "nao_entregues"),
                 ("inad", "inadimplentes_liquido"), ("clientes", "qtd_clientes_total"),
                 ("clientes_venc", "qtd_clientes_vencidos")]
        fora = [f"{a}: {k[a]:,.2f} × dash {float(r[b]):,.2f}" for a, b in pares if abs(k[a] - float(r[b])) > 0.5]
        if fora:
            aviso(f"inadimplência {dia:%d/%m/%Y} não bate com o dash: " + "; ".join(fora))
    except Exception as exc:
        aviso(f"não deu pra conferir a inadimplência com o histórico do dash: {exc!r}")


def slide_inadimplencia(m, ano):
    """S31 — o painel de cobrança na posição do FIM do mês do deck, comparado com
    o fim do mês anterior. O relatório colava o print do dashboard; aqui o painel
    é desenhado com os mesmos números, tirados da foto que o próprio
    ControleInadimplencia.py arquiva a cada fechamento (historico/). Sem foto do
    mês, cai na posição arquivada pelo build (_cache) e, por último, na viva."""
    fim_mes = date(ano + m // 12, m % 12 + 1, 1) - timedelta(days=1)
    f = _inad_foto(fim_mes)
    if f is not None:
        _registra("inadimplência (foto do mês)", f)
        carteira = INAD_CARTEIRA if (ano, m) <= INAD_CARTEIRA_ATE else None
        k = _inad_kpis(f, carteira)
        if carteira is None:
            _confere_kpi_dash(fim_mes, k)
        ini = date(fim_mes.year, fim_mes.month, 1) - timedelta(days=1)
        fa = _inad_foto(ini)
        # a variação compara com o mês anterior NA MESMA regra — é o que o dash faz
        ka = _inad_kpis(fa, carteira) if fa is not None else None
        return {"t": "inadimplencia", "n": 31, "titulo": "VENDAS — INADIMPLÊNCIAS E RECEBÍVEIS",
                "sub": f"Posição {MESES[m-1].upper()}/{ano}",
                "k": {x: k[x] for x in ("total", "venc", "aj", "ne", "inad", "avencer",
                                         "clientes", "clientes_venc")},
                "ant": ({x: ka[x] for x in ("total", "venc", "aj", "ne", "inad", "avencer")}
                        if ka else None),
                "ref_ant": ini.strftime("%d/%m/%Y") if ka else None,
                "anos": k["anos"]}
    # Sem a foto do fim do mês o slide fica pendente. Cair na planilha viva (ou
    # numa posição arquivada de outra data) punha no deck de maio a carteira de
    # 31/08 — número de outro mês com cara de certo.
    return pend(31, "VENDAS — INADIMPLÊNCIAS E RECEBÍVEIS", f"Posição {MESES[m-1].upper()}/{ano}",
                "controle-de-inadimplencia → output_pbi/historico",
                f"sem foto da carteira em {fim_mes.strftime('%d/%m/%Y')}; rode o ControleInadimplencia.py "
                f"com a base do fechamento")


# ============================================================== Vendas (S29–S35)
VENDEDOR_COMITE = "CARLA"


def _mapa_vendas_do_mes(ano: int, m: int):
    """Mapa de vendas do FECHAMENTO do mês: a primeira versão gerada depois do fim
    do mês (o prefixo do nome é a data). O mais novo pode ter revisado o passado
    — foi o caso de março/26, que caiu de 749.050 para 670.050 na Semana entre as
    versões de julho e de agosto —, e o deck de um mês fechado não muda por isso.
    Sem versão posterior ao mês (mês corrente), vale a mais nova."""
    raiz = Path(MAPA_VENDAS_DIR).parent
    fim = date(ano + m // 12, m % 12 + 1, 1)
    cands = []
    for f in raiz.rglob("*_PG_Mapa Vendas*.xlsx"):
        mm = RE_PREFIXO_DATA.match(f.name)
        if f.name.startswith("~$") or not mm:
            continue
        try:
            d = datetime.strptime(mm.group(1), "%y%m%d").date()
        except ValueError:
            continue
        cands.append((d, f.stat().st_mtime, f))
    depois = sorted(c for c in cands if c[0] >= fim)
    if depois:
        return depois[0][2]
    return max(cands)[2] if cands else None


def _evento_vendas(tipo, nome) -> str:
    """Rótulo da origem como o relatório: 'Venda Direta' ou o NOME do evento
    ('XVI Semana de Negócios PG'). O tipo ('LEILAO PROPRIO') não serve de rótulo,
    e a planilha grafa a mesma Semana com um e com dois espaços."""
    if "DIRETA" in _norm(tipo or "") or not _s(nome):
        return "Venda Direta"
    n = " ".join(_norm(nome).split())
    return titulo_pt(n)


def slides_vendas(m, ano, meta_anual=4_500_000):
    """S29 resultado acumulado e S30 detalhamento. Filtro obrigatório: VENDEDOR =
    CARLA, sem CANCELADO (regra do guia). Colunas do MAPA VENDAS (1-based): 8
    valor da venda, 11 tipo de evento, 12 nome do evento, 15 vendedor, 19 status
    contrato, 22 ano, 23 mês."""
    try:
        src = _mapa_vendas_do_mes(ano, m) or _latest_by_yymmdd(MAPA_VENDAS_DIR, "*_PG_Mapa Vendas.xlsx",
                                                                "mapa de vendas")
        wb = _load(_registra("mapa de vendas", src))
    except Exception as e:
        p = pend(29, "VENDAS — RESULTADO ACUMULADO", "", "PG_Mapa Vendas.xlsx, aba MAPA VENDAS",
                 f"não consegui abrir: {e}")
        return [p, dict(p, n=30, titulo="VENDAS — DETALHAMENTO POR MÊS E EVENTO")]
    ws = wb["MAPA VENDAS"]
    por_mes = {}
    for i, r in enumerate(ws.iter_rows(values_only=True), 1):
        if i < 3 or len(r) < 23 or r[21] is None:
            continue
        # a coluna traz o nome completo do vendedor ("CARLA ...") — comparar por
        # igualdade zerava o slide inteiro
        if VENDEDOR_COMITE not in _norm(r[14]):
            continue
        if "CANCELAD" in _norm(r[18]):
            continue
        a, mm = _to_num(r[21]), _to_num(r[22])
        if a != ano or not mm or mm > m:
            continue
        v = _to_num(r[7]) or 0
        ev = _evento_vendas(r[10], r[11])
        por_mes.setdefault(int(mm), {}).setdefault(ev, 0)
        por_mes[int(mm)][ev] += v
    wb.close()
    ytd = sum(sum(d.values()) for d in por_mes.values())
    mes_v = sum(por_mes.get(m, {}).values())
    pct = ytd / meta_anual if meta_anual else 0
    mes_nome = MESES[m - 1]
    meses = [{"mes": MESES[mm - 1].upper(), "abr": ABR[mm - 1], "total": sum(por_mes[mm].values()),
              "eventos": [[ev, v] for ev, v in sorted(por_mes[mm].items(), key=lambda kv: -kv[1])]}
             for mm in sorted(por_mes)]
    return [
        {"t": "vendas_acum", "n": 29, "titulo": f"VENDAS {ano} — RESULTADO ACUMULADO — {VENDEDOR_COMITE}",
         "sub": "",
         "kpis": [{"v": brl_mil(mes_v), "l": f"Vendas {mes_nome}", "s": "Realizado no mês", "cor": "ouro"},
                  {"v": brl_mil(ytd), "l": "Acumulado YTD", "s": f"Jan–{ABR[m-1]} {ano}", "cor": "navy"},
                  # o relatório de agosto/2026 passou a trazer a média do ano
                  # (acumulado ÷ meses decorridos)
                  {"v": brl_mil(ytd / m), "l": "Média Mensal", "s": f"Jan–{ABR[m-1]} {ano}", "cor": "azul"},
                  {"v": brl_mil(meta_anual), "l": "Meta Anual", "s": f"Objetivo {ano}", "cor": "ardosia"},
                  {"v": brl_mil(max(meta_anual - ytd, 0)), "l": "Saldo para Meta", "s": "Ainda a realizar",
                   "cor": "navy"}],
         "pct": pct, "barra": f"{pct*100:.0f}% da meta atingida",
         "colunas": [{"rot": x["abr"], "v": x["total"]} for x in meses]},
        {"t": "vendas_mes", "n": 30,
         "titulo": f"VENDAS — JANEIRO A {mes_nome.upper()}/{str(ano)[2:]} — {VENDEDOR_COMITE}",
         "sub": "",
         "meses": meses},
    ]


# ENTREGAR (1-based): 2 doadora, 3 garanhão, 4 data venda, 6 comprador, 7 cota,
# 11 valor, 12 status pgto, 13 status embrião.  RECEBER: 6 vendedor.
S32 = ("QUITADO", "PAGANDO")
S33 = ("PAUSAD", "APOS CONF", "APÓS CONF")
S34 = ("DIREITO", "TROCA")


def _data_contrato(v):
    """Data como vem na planilha (datetime, 'dd/mm/aaaa' ou só o ano) -> (date|None, texto)."""
    if hasattr(v, "strftime"):
        return (v.date() if hasattr(v, "date") else v), v.strftime("%d/%m/%y")
    t = _s(v)
    mm = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", t or "")
    if mm:
        d = date(int(mm.group(3)), int(mm.group(2)), int(mm.group(1)))
        return d, d.strftime("%d/%m/%y")
    return None, (t or "—")


def _cota_txt(c):
    """A cota do contrato, em PORCENTAGEM.

    A planilha guarda fração — 0,5 / 1 / 0,25 são os três valores que existem hoje nos
    32 slides de contrato (172, 134 e 8 ocorrências). Escrito como `0.5`, o número lia
    como "meio embrião" e ninguém sabia se era cota, quantidade ou preço; `50%` é como
    o haras fala.

    Multiplica direto, sem adivinhar convenção: se a planilha um dia passar a guardar
    50 em vez de 0,5, sai "5000%" e alguém repara. Um guard "se for maior que 1 já é
    porcentagem" esconderia a troca e só apareceria numa conta errada meses depois.
    """
    if not c:
        return "—"
    pct = round(c * 100, 2)
    return f"{pct:g}".replace(".", ",") + "%"


def garanhao_contrato(txt) -> str:
    """Garanhão do contrato. 'PAO GRANDE ESCOLHE' não é animal — é o haras que
    escolhe o garanhão — e abreviado ('PG Escolhe') lia como nome."""
    if not _s(txt):
        return "—"
    if _chave_dre(txt) == "PAOGRANDEESCOLHE":
        return "Pao Grande Escolhe"
    return titulo_pt(txt)


def slides_embrioes(m, ano):
    """S32–S35 — contratos de embrião, na ordem da planilha (que já vem por
    doadora) e com a altura de linha padrão que o haras pediu em junho. Contrato
    vendido DEPOIS do mês do deck não entra: o deck de agosto não mostra venda
    de setembro."""
    try:
        wb = _load(_registra("embriões a entregar", EMB_COMERCIAIS))
    except Exception as e:
        base = pend(32, "VENDAS — EMBRIÕES VENDIDOS A FAZER", "", EMB_COMERCIAIS.name,
                    f"não consegui abrir: {e}")
        return [base, dict(base, n=33), dict(base, n=34),
                dict(base, n=35, titulo="ESTAÇÃO DE MONTA — EMBRIÕES COMPRADOS A RECEBER")]
    fim_mes = date(ano + m // 12, m % 12 + 1, 1) - timedelta(days=1)

    def linhas(aba):
        out = []
        for i, r in enumerate(wb[aba].iter_rows(values_only=True), 1):
            if i < 4 or len(r) < 13 or r[1] is None:
                continue
            d, dtxt = _data_contrato(r[3])
            if d and d > fim_mes:
                continue
            out.append({"doadora": nome_animal(r[1], curto=False),
                        "garanhao": garanhao_contrato(r[2]),
                        "data": dtxt, "contraparte": pessoa_curta(r[5]),
                        "cota": _cota_txt(_to_num(r[6])), "valor": brl_k(_to_num(r[10])),
                        "pgto": _s(r[11]) or "", "status": _s(r[12]) or ""})
        return out

    ent = linhas("ENTREGAR")
    rec = linhas("RECEBER")
    wb.close()
    af = lambda x: _norm(x["status"]).startswith("A FAZER")
    tem = lambda x, ks: any(k in _norm(x["pgto"]) for k in ks)

    def slide(n, titulo, sub, lst, rotulo_contra="COMPRADOR", col_doadora="DOADORA", pgto=None):
        return {"t": "contratos", "n": n, "titulo": titulo,
                "sub": f"{len(lst)} contratos",
                "cols": [col_doadora, "GARANHÃO", "DATA", rotulo_contra, "CT", "VALOR", "PGTO"],
                "rows": [[x["doadora"], x["garanhao"], x["data"], x["contraparte"], x["cota"],
                          x["valor"], (pgto(x) if pgto else x["pgto"])] for x in lst]}

    s33 = [x for x in ent if af(x) and tem(x, S33 + ("A PAGAR",))]
    tem_a_pagar = any("A PAGAR" in _norm(x["pgto"]) for x in s33)
    s34 = [x for x in ent if _norm(x["status"]).startswith("REPOSI") or (af(x) and tem(x, S34))]
    return [
        slide(32, "VENDAS — EMBRIÕES VENDIDOS A FAZER (QUITADO / PAGANDO)",
              "Status: A fazer  ·  Pgto: Quitado ou Pagando", [x for x in ent if af(x) and tem(x, S32)]),
        slide(33, "VENDAS — EMBRIÕES VENDIDOS A FAZER (PGTO PAUSADO / APÓS CONF.)",
              "Status: A fazer  ·  Pgto: Pausado" + (", Após confirmação ou A pagar" if tem_a_pagar
                                                    else " ou Após confirmação"), s33),
        # Até julho/2026 a coluna repetia o status do embrião ('Reposição'); o
        # relatório de agosto (nas duas versões) mostra nela o PAGAMENTO, como
        # nos outros três slides de contrato (Quitado, Troca/Direito)
        slide(34, "VENDAS — EMBRIÕES DE DIREITO / REPOSIÇÃO",
              "Status: Reposição ou A fazer  ·  Pgto: Direito / Troca", s34),
        slide(35, "ESTAÇÃO DE MONTA — EMBRIÕES COMPRADOS A RECEBER",
              'Status "A Fazer" — ainda não produzidos', [x for x in rec if af(x)],
              "VENDEDOR", "DOADORA (ORIGEM)"),
    ]


# ============================= Conteúdo escrito à mão (S08, S23–S27, S38, S39)
# Comentário do DRE, exposição, manejo e foto não saem de planilha: são escritos
# todo mês. Até 31/08/2026 ficavam só em `_docs/comite_conteudo.json`, editado
# na mão por quem tinha o repo aberto. Agora a fonte PRINCIPAL é a tabela
# comite_conteudo no Supabase do hub — editável direto pelo hub (Ana/Aline/
# Arthur). O JSON local virou seed/backup: só entra se o Supabase não
# responder OU não tiver aquele mês ainda (ex.: mês seguinte, antes de
# alguém editar pelo hub — sem isso o slide vira placeholder à toa se o
# conteúdo já existe no JSON de uma migração antiga).
CONTEUDO = REPO / "_docs" / "comite_conteudo.json"
CONTEUDO_HUB = REPO / "_cache" / "comite_conteudo_hub.json"
CAMPOS_CONTEUDO = ("comentarios", "exposicoes", "manejo", "fotos", "pendencias")
FALTA_CONTEUDO = "escreva o conteúdo desse mês pelo hub (aba Comitê) ou em _docs/comite_conteudo.json"


def _supabase_env():
    """.env do repo primeiro; variável de ambiente depois — na Azure não há .env e as
    App Settings chegam como variáveis (sem isto o comitê na nuvem não achava o banco)."""
    cfg = dotenv_values(REPO / ".env")
    url = (cfg.get("SUPABASE_URL") or os.getenv("SUPABASE_URL") or "").rstrip("/")
    key = cfg.get("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    return (url, key) if url and key else (None, None)


def le_conteudo():
    """Supabase primeiro (fonte principal); JSON local só tapa buraco —
    mês que o Supabase não tem ainda, ou o serviço fora do ar."""
    local = {}
    if CONTEUDO.exists():
        d = json.loads(CONTEUDO.read_text(encoding="utf-8"))
        local = {k: v for k, v in d.items() if re.fullmatch(r"\d{4}-\d{2}", k)}

    url, key = _supabase_env()
    if not url:
        print("  [conteudo] sem SUPABASE_URL/SERVICE_ROLE no .env — usando só o JSON local")
        return local
    try:
        r = requests.get(
            # select=* e não a lista de colunas: `pendencias` entrou depois
            # (migration 20260924) e pedir coluna que o banco ainda não tem é 400
            f"{url}/rest/v1/comite_conteudo?select=*",
            headers={"apikey": key, "Authorization": f"Bearer {key}"}, timeout=15,
        )
        r.raise_for_status()
        remoto = {row["mes"]: {k: row.get(k) for k in CAMPOS_CONTEUDO} for row in r.json()}
        _CONTEUDO_EDITADO.update({row["mes"]: row.get("updated_at") for row in r.json()})
    except Exception as exc:
        print(f"  [conteudo] Supabase indisponível ({exc!r}) — usando só o JSON local")
        return local

    # a cópia do que o hub tinha nesta rodada (fica em _cache, fora do Git — tem
    # nome de animal). A auditoria cita a tabela, com a data de edição do mês do
    # deck (ver _registra_conteudo), e não esta cópia.
    try:
        CONTEUDO_HUB.parent.mkdir(parents=True, exist_ok=True)
        CONTEUDO_HUB.write_text(json.dumps(remoto, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    except OSError as exc:
        print(f"  [conteudo] não gravei a cópia local ({exc!r})")

    # remoto manda; mês que só existe no JSON (não migrado/editado ainda) sobrevive
    faltando_no_remoto = sorted(set(local) - set(remoto))
    if faltando_no_remoto:
        print(f"  [conteudo] só no JSON local (não migrado pro Supabase ainda): "
              f"{', '.join(faltando_no_remoto)}")
    return {**local, **remoto}


_CONTEUDO_EDITADO: dict = {}


def _registra_conteudo(rotulo, chave):
    """Conteúdo escrito no hub: a linha do mês na tabela, com a data da última
    edição. Mês que só existe no JSON local (não migrado) cita o JSON."""
    if chave in _CONTEUDO_EDITADO:
        _registra_remoto(rotulo, f"comite_conteudo · {chave}",
                         "Supabase › tabela comite_conteudo (aba Comitê do hub)",
                         _CONTEUDO_EDITADO[chave])
    elif CONTEUDO.exists():
        _registra(rotulo, CONTEUDO)


def conteudo_do_mes(todos, chave):
    """Só conteúdo do próprio mês — puxar de um mês futuro colocaria no deck de
    janeiro a exposição que ainda não tinha acontecido."""
    return todos.get(chave, {})


# ------------------------------------------- comentários do DRE: o card do Trello
# A controladoria comenta o DRE do Haras todo mês no Trello (quadro "Fluxo de
# Caixa", card "DRE Haras - <Mês> <ano>"): um comentário "COMENTÁRIOS DRE (HPG) –
# AGOSTO/26" com cada natureza que variou, o valor e o porquê. É dele que o
# relatório do haras tira o slide de comentários — o deck lê direto da fonte.
# Os valores do comentário são os do CAIXA (recebimento, parcela paga): custos e
# despesas são iguais nos dois modelos, receita e investimento não. Por isso o
# ∆ de cada categoria sai da face Real x Orçado (Caixa).
TRELLO_API = "https://api.trello.com/1"
TRELLO_QUADRO = "Fluxo de Caixa"
TRELLO_CACHE = REPO / "_cache" / "trello"
_trello_cards: dict = {}

# cabeçalho do comentário -> categoria do slide (None = cabeçalho de bloco,
# que não muda a categoria). A chave é o texto normalizado por _chave_dre.
CAT_TRELLO = {
    "RECEITA": "Receitas", "RECEITAS": "Receitas", "VENDADEANIMAISEPRODUTOS": "Receitas",
    "EMBRIOES": "Receitas", "COBERTURAS": "Receitas", "OVULOS": "Receitas", "ANIMAIS": "Receitas",
    "OUTRASRECEITAS": "Receitas", "OUTRASRECEITASCOMOHARAS": "Receitas", "RECEITASFINANCEIRAS": "Receitas",
    "DEDUCOESECANCELAMENTOS": "Deduções", "CANCELAMENTOS": "Deduções", "CUSTOSDEVENDA": "Deduções",
    "CUSTOSDEVENDAS": "Deduções",
    "DESPESA": None, "DESPESAS": None, "CUSTOSINDIRETOSDEPRODUCAO": None,
    "VOLUMOSOECONCENTRADO": "Volumoso e Concentrado", "SANIDADE": "Sanidade",
    "REPRODUCAO": "Reprodução", "PISTA": "Pista", "REGISTROSETRANSFERENCIAS": "Registros e Transferências",
    "MANUTENCAO": "Manutenção", "CONSUMODEAGUAELUZ": "Consumo de Água e Luz",
    "DESPESASCOMPESSOAL": "Pessoal", "DESPESASADMINISTRATIVAS": "Desp. Administrativas",
    "ARRENDAMENTOS": "Arrendamentos",
    "INVESTIMENTOS": "Investimentos", "MAQUINASEEQUIPAMENTOS": "Investimentos",
    "INFRAESTRUTURA": "Investimentos", "ANIMAISEPRODUTOS": "Investimentos",
    "COMPRADEANIMAIS": "Investimentos", "COMPRADEPRODUTOS": "Investimentos",
}
# ordem do DRE e a linha da face (Caixa) que dá o ∆ da categoria
FACE_CAT = {
    "Receitas": "Receita Bruta", "Deduções": "Deduções e Cancelamentos",
    "Volumoso e Concentrado": "Volumoso E Concentrado", "Sanidade": "Sanidade",
    "Reprodução": "Reprodução", "Pista": "Pista", "Registros e Transferências": "Registros e Transferências",
    "Manutenção": "Manutenção", "Consumo de Água e Luz": "Consumo de ÁGua e Luz",
    "Pessoal": "Despesas Com Pessoal", "Desp. Administrativas": "Despesas Administrativas",
    "Arrendamentos": "Despesas - Arrendamentos", "Investimentos": "Investimentos",
}


def _trello_credenciais():
    """TRELLO_API_KEY/TOKEN do ambiente ou de um .env (o do repo ou o da pasta
    dos repositórios, onde as rotinas do P&C guardam). Nunca no Git."""
    import os
    k, t = os.environ.get("TRELLO_API_KEY"), os.environ.get("TRELLO_TOKEN")
    if k and t:
        return k, t
    for pasta in (REPO, *REPO.parents[:2]):
        env = pasta / ".env"
        if env.exists():
            cfg = dotenv_values(env)
            if cfg.get("TRELLO_API_KEY") and cfg.get("TRELLO_TOKEN"):
                return cfg["TRELLO_API_KEY"], cfg["TRELLO_TOKEN"]
    return None, None


def _card_do_mes(nome: str, m: int, ano: int) -> bool:
    """'DRE Haras - Agosto 2026', 'DRE Haras - Maio/26': o nome varia de mês pra mês."""
    mm = re.match(r"\s*DRE\s+Haras\s*-\s*(.+)$", nome or "", re.I)
    if not mm:
        return False
    per = _chave_dre(mm.group(1))
    return per.startswith(_chave_dre(ABR[m - 1])) and per.endswith(str(ano)[2:])


def comentario_trello(m: int, ano: int):
    """Texto do comentário 'COMENTÁRIOS DRE (HPG)' do mês. Vem do Trello e fica
    arquivado em _cache/trello; sem API (sem credencial, fora do ar), vale o
    arquivado. None se o mês não tem esse comentário."""
    cache = TRELLO_CACHE / f"dre_haras_{ano}-{m:02d}.json"
    key, tok = _trello_credenciais()
    if key:
        try:
            q = {"key": key, "token": tok}

            def get(caminho, **kw):
                r = requests.get(f"{TRELLO_API}{caminho}", params={**q, **kw}, timeout=30)
                r.raise_for_status()
                return r.json()
            if not _trello_cards:
                quadros = [b for b in get("/members/me/boards", fields="name,closed") if not b["closed"]]
                # o quadro do fluxo de caixa primeiro: o Kanban do P&C tem card
                # com o mesmo nome, mas sem o comentário
                quadros.sort(key=lambda b: b["name"].strip() != TRELLO_QUADRO)
                _trello_cards["lista"] = [dict(c, quadro=b["name"]) for b in quadros
                                          for c in get(f"/boards/{b['id']}/cards/all", fields="name")]
            for card in [c for c in _trello_cards["lista"] if _card_do_mes(c["name"], m, ano)]:
                acoes = get(f"/cards/{card['id']}/actions", filter="commentCard", limit=100)
                # o card também tem as 'Observações relevantes YTD' e o recado da
                # planilha; vale o comentário do mês, o mais recente (vem primeiro)
                for a in acoes:
                    txt = a["data"]["text"]
                    if _chave_dre(txt[:60]).startswith("COMENTARIOSDRE"):
                        TRELLO_CACHE.mkdir(parents=True, exist_ok=True)
                        salvo = {"card": card["name"], "quadro": card.get("quadro"),
                                 "data": a["date"], "texto": txt}
                        cache.write_text(json.dumps(salvo, ensure_ascii=False, indent=1), encoding="utf-8")
                        _registra_trello(salvo)
                        return txt
            return None
        except Exception as exc:
            print(f"  [trello] indisponível ({exc!r}) — usando o comentário arquivado")
    if cache.exists():
        salvo = json.loads(cache.read_text(encoding="utf-8"))
        _registra_trello(salvo, arquivado=True)
        return salvo.get("texto")
    return None


def _registra_trello(salvo: dict, arquivado: bool = False):
    """O card e a data do comentário — não a cópia em _cache/trello."""
    caminho = f"Trello › quadro {salvo.get('quadro') or TRELLO_QUADRO} › comentário COMENTÁRIOS DRE (HPG)"
    if arquivado:
        caminho += " · cópia arquivada (Trello indisponível nesta rodada)"
    _registra_remoto("Comentários do DRE (Trello)", salvo.get("card") or "—", caminho, salvo.get("data"))


# natureza, o valor entre parênteses (em mil) e a explicação de um item do comentário
RE_ITEM_TRELLO = re.compile(r"^(?P<nome>.*?)\s*\(\s*(?P<sin>[-−–]?)\s*R\$\s*(?P<num>\d[\d.,]*)\s*[kK]?\s*\)?\s*:?\s*(?P<txt>.*)$")


def _item_trello(linha: str):
    """'Ração (R$ 1K): Gasto abaixo do orçado' -> ('Ração', '+R$ 1k', 'Gasto...').
    Aguenta o que a formatação do comentário varia: parêntese sem fechar, dois
    pontos dentro do negrito, natureza sem valor."""
    s = re.sub(r"^[-•.\s]+", "", linha.replace("**", "")).strip()
    mm = RE_ITEM_TRELLO.match(s)
    if mm:
        num = mm.group("num").rstrip(".,")
        zero = not re.sub(r"[0.,]", "", num)
        sinal = "" if zero else ("-" if mm.group("sin") else "+")
        return mm.group("nome").strip(" :"), f"{sinal}R$ {num}k", mm.group("txt").strip()
    nome, _, txt = s.partition(":")
    return nome.strip(), None, txt.strip()


def _nome_natureza(nome: str) -> str:
    """'Receita Com Venda De Embrião A Coletar' -> 'Receita com Venda de Embrião a Coletar'."""
    ws = nome.split()
    return " ".join(w.lower() if i and w.upper() in PARTICULAS else w for i, w in enumerate(ws))


def itens_trello(texto: str, face_cx: list) -> list:
    """O comentário do mês em categorias, na ordem do DRE: [{cat, delta, txt}],
    txt = uma natureza por linha, com o valor e a explicação dela."""
    cats, cat = {}, None
    for bruto in texto.splitlines():
        l = bruto.strip()
        if not l:
            continue
        bullet = l[0] in "-•"
        limpo = re.sub(r"^[-•.\s]+", "", l.replace("**", "")).strip()
        if limpo.startswith("=>"):
            ch = _chave_dre(limpo[2:])
            if ch in CAT_TRELLO:
                cat = CAT_TRELLO[ch] or cat
            continue
        if not limpo or _chave_dre(limpo).startswith("COMENTARIOSDRE"):
            continue
        nome, val, txt = _item_trello(limpo)
        ch = _chave_dre(nome)
        if ch in CAT_TRELLO and not txt:
            # cabeçalho — com hífen ou sem, com o valor do grupo ou sem
            cat = CAT_TRELLO[ch] or cat
            continue
        if not bullet and not txt:
            continue
        alvo = "Arrendamentos" if re.search(r"(?i)arrendamento|vassouras", nome) else cat
        if not alvo:
            continue
        t = f"{_nome_natureza(nome)} ({val})" if val else _nome_natureza(nome)
        if txt:
            txt = re.sub(r"\s+", " ", txt)
            txt = re.sub(r"\s+([.,;:])", r"\1", txt)
            txt = re.sub(r"[;,]\s*$", ".", txt)
            t += f": {txt}"
        # a grafia da casa é sem til (relatório, planilhas, hub)
        t = re.sub(r"P[ãÃ]o Grande", "Pao Grande", t)
        cats.setdefault(alvo, []).append("• " + t)
    por = {_chave_dre(l["nome"]): l for l in face_cx}
    out = []
    for c in FACE_CAT:
        if c not in cats:
            continue
        l = por.get(_chave_dre(FACE_CAT[c]))
        dk = l["v"][2] if l else None
        if dk is None:
            delta = ""
        else:
            r = int(abs(dk) + 0.5) * (1 if dk >= 0 else -1)
            delta = f"{'+' if r > 0 else '-' if r < 0 else ''}R${abs(r):,.0f}k".replace(",", ".")
        out.append({"cat": c, "delta": delta, "txt": "\n".join(cats[c])})
    return out


# ------------------------------------- conferência do comentário × DRE caixa
# O ∆ que o comentário cita é digitado pela Controladoria, e o deck mostra o texto
# como veio. Em ago/26 quatro não batiam com o DRE vigente — um ainda com o orçado
# de antes da revisão (v2 → v3), dois sem reproduzir em versão nenhuma — e o deck
# mostrava um número na página de comentários e outro na análise. Cada natureza
# citada é casada com a linha de mesmo nome no DRE caixa do mês; o que não bate vai
# para o log do pedido e para a auditoria, nunca para o slide: o texto é da
# Controladoria, e quem corrige é ela, no Trello.
_CONFERENCIAS: dict = {}


def _chave_solta(x) -> str:
    """Nome sem o parêntese e sem o S do fim de cada palavra, para o que o
    comentário escreve diferente da base: 'Consumo De Luz' × 'CONSUMO DE LUZ (30%)',
    'Custos RJ' × 'CUSTO RJ'."""
    x = unicodedata.normalize("NFKD", str(x)).encode("ascii", "ignore").decode().upper()
    x = re.sub(r"\([^)]*\)", " ", x)
    return "".join(re.sub(r"S$", "", w) for w in re.findall(r"[A-Z0-9]+", x))


def _k_citado(v: float, fmt: str = "g") -> str:
    """-R$ 3k como o comentário escreve; fmt '.1f' dá o ∆ do DRE, -R$ 3,4k."""
    return f"{'-' if v < 0 else '+' if v > 0 else ''}R$ " + f"{abs(v):{fmt}}k".replace(".", ",")


def confere_trello(texto: str, m: int, ano: int):
    """Cada natureza do comentário que traz valor × ∆ (realizado − orçado) da linha
    de mesmo nome no DRE caixa do mês. Bate quando o citado é o ∆ arredondado — o
    comentário escreve em mil, meio pra longe do zero. Nome que existe em mais de um
    bloco (Ração do Haras e a de Vassouras) bate se um deles bater; se nenhum bate,
    a divergência mostra o mais próximo do citado. None quando o DRE do mês não
    está na base."""
    h = le_historico()
    if not h:
        return None
    g = h["geral"]
    df = g[(g["Centro de Custo"] == "HPG") & (g["Modelo"] == "Caixa")
           & (g["ano"] == ano) & (g["mes"] == m)]
    if df.empty:
        print(f"  [trello] DRE caixa de {MESES[m-1].lower()}/{ano} fora da base — comentário não conferido")
        return None
    nat = df["Natureza de Lançamento"]
    df = df.assign(_k=nat.map(_chave_dre), _s=nat.map(_chave_solta),
                   _o=df["Orçado"].map(lambda x: num(x) or 0.0),
                   _r=df["Realizado"].map(lambda x: num(x) or 0.0))

    def candidatos(nome):
        k = _chave_dre(nome)
        c = df[df["_k"] == k]
        s = _chave_solta(nome)
        if c.empty:
            c = df[df["_s"] == s]
        # 'Receita Com Venda De Óvulo' no comentário; 'ÓVULOS' na base
        if c.empty and s.startswith("RECEITACOMVENDADE"):
            c = df[df["_s"] == s[len("RECEITACOMVENDADE"):]]
        # o bloco de arrendamento o comentário chama como a face ('Arrendamento
        # Vassouras'); a base, pelo nome do bloco. Só depois do nome: 'Arrendamento
        # De Pasto (Vassouras)' é a natureza dentro do bloco, não ele inteiro
        if c.empty and "ARRENDAMENTO" in k and ("LUDIA" in k or "VASSOURAS" in k):
            alvo = _chave_dre(_LUDIA if "LUDIA" in k else _VASSOURAS)
            c = df[(df["_k"] == alvo) & df["É Subtotal"].astype(bool)]
        return c

    conferidos, divergem, sem_par = 0, [], []
    for bruto in texto.splitlines():
        mm = RE_ITEM_TRELLO.match(re.sub(r"^[-•·.\s]+", "", bruto.replace("**", "")).strip())
        if not mm:
            continue
        nome = mm.group("nome").strip(" :")
        txt_num = mm.group("num").rstrip(".,")
        casas = len(txt_num.split(",")[1]) if "," in txt_num else 0
        citado = float(txt_num.replace(".", "").replace(",", ".")) * (-1 if mm.group("sin") else 1)
        c = candidatos(nome)
        if c.empty:
            sem_par.append({"nome": nome, "citado": citado})
            continue
        conferidos += 1
        deltas = (c["_r"] - c["_o"]) / 1000.0
        perto = (deltas - citado).abs().idxmin()
        if abs(deltas[perto] - citado) <= 0.5 * 10 ** -casas + 1e-6:
            continue
        divergem.append({"nome": nome, "citado": citado, "dre": float(deltas[perto]),
                         "orcado": float(c.at[perto, "_o"]), "realizado": float(c.at[perto, "_r"])})

    print(f"  [trello] {MESES[m-1].lower()}/{ano}: {conferidos} valores do comentário conferidos "
          f"com o DRE caixa, {len(divergem)} não batem"
          + (f", {len(sem_par)} sem natureza de mesmo nome no DRE" if sem_par else ""))
    for d in divergem:
        print(f"  [trello]   {d['nome']}: comentário {_k_citado(d['citado'])}, "
              f"DRE {_k_citado(d['dre'], '.1f')} "
              f"(orçado {brl_cheio(d['orcado'])}, realizado {brl_cheio(d['realizado'])})")
    for d in sem_par:
        print(f"  [trello]   {d['nome']} ({_k_citado(d['citado'])}): sem natureza de mesmo nome no DRE")
    return {"conferidos": conferidos, "divergem": divergem, "sem_par": sem_par}


# Largura de avanço da Calibri (unidades de 2048/em) — a MESMA tabela do
# layout.js, para o build repartir o texto nos slides com a conta que o
# desenho vai fazer.
_LARG_CALIBRI = {
    ' ': 463, '!': 544, '"': 821, '#': 1038, '$': 1038, '%': 1464, '&': 1397, "'": 452, '(': 621, ')': 621,
    '*': 1038, '+': 1038, ',': 511, '-': 627, '.': 517, '/': 791, ':': 548, ';': 548, '<': 1038, '=': 1038,
    '>': 1038, '?': 950, '@': 1823, 'A': 1185, 'B': 1114, 'C': 1092, 'D': 1260, 'E': 1000, 'F': 941,
    'G': 1292, 'H': 1276, 'I': 516, 'J': 653, 'K': 1064, 'L': 861, 'M': 1751, 'N': 1322, 'O': 1356,
    'P': 1058, 'Q': 1378, 'R': 1112, 'S': 941, 'T': 998, 'U': 1314, 'V': 1162, 'W': 1822, 'X': 1063,
    'Y': 998, 'Z': 959, 'a': 981, 'b': 1076, 'c': 866, 'd': 1076, 'e': 1019, 'f': 625, 'g': 964, 'h': 1076,
    'i': 470, 'j': 490, 'k': 931, 'l': 470, 'm': 1636, 'n': 1076, 'o': 1080, 'p': 1076, 'q': 1076, 'r': 714,
    's': 801, 't': 686, 'u': 1076, 'v': 925, 'w': 1464, 'x': 887, 'y': 927, 'z': 809, '—': 1843, '–': 1024,
    '·': 517, '×': 1038, '∆': 1170, '…': 1400, 'º': 700, 'ª': 700, '|': 940, '_': 1024, '[': 621, ']': 621}
_PT_PX = 128 / 72


def _largura(txt: str, pt: float) -> float:
    u = 0
    for ch in str(txt or ""):
        w = _LARG_CALIBRI.get(ch)
        if w is None:
            w = _LARG_CALIBRI.get(unicodedata.normalize("NFD", ch)[0])
        if w is None:
            w = 1038 if ch.isdigit() else (2048 if ord(ch) > 0x2000 else 1000)
        u += w
    return u / 2048 * pt * _PT_PX


def _n_linhas(txt: str, pt: float, w: float) -> int:
    """Quantas linhas o texto ocupa em `w` px quebrando por palavra (nLinhas do layout.js)."""
    n = 0
    for par in str(txt or "").split("\n"):
        pal = par.split()
        if not pal:
            n += 1
            continue
        esp, k, usado = _largura(" ", pt), 1, 0.0
        for p in pal:
            lp = _largura(p, pt)
            if not usado:
                usado = lp
            elif usado + esp + lp <= w * 0.97:
                usado += esp + lp
            else:
                k, usado = k + 1, lp
        n += k
    return n


def _paginas_comentarios(itens: list) -> list:
    """Reparte as categorias em slides pela altura que o texto vai ocupar no
    layout (faixa de 966 px; linha = 1,2 × corpo). Enche a página contando com o
    corpo de 7 pt — o layout começa em 7,63 e desce até caber."""
    def altura(it, pt):
        return max(63.9, _n_linhas(it["txt"], pt, 966.4) * pt * _PT_PX * 1.2 + 10.4) + 1.2
    util = 712 - 124.2
    pags, atual = [], []
    for it in itens:
        if atual and sum(altura(x, 7.0) for x in atual + [it]) > util:
            pags.append(atual)
            atual = []
        atual.append(it)
    if atual:
        pags.append(atual)
    return pags


def slides_comentarios(c, m, ano):
    """S8 — comentários do mês: o do Trello (controladoria) quando existe; senão
    o escrito à mão no hub; senão o slide fica pendente, para escrever."""
    texto = comentario_trello(m, ano)
    titulo = f"COMENTÁRIOS — {MESES[m-1].upper()} {ano}"
    _CONFERENCIAS[f"{ano}-{m:02d}"] = confere_trello(texto, m, ano) if texto else None
    if texto:
        face_cx = _na_ordem_oficial(dre_mes("HPG", "Caixa", ano, m),
                                    gabarito(DRE_HARAS, "Real x Orçado (Caixa)"))
        itens = itens_trello(texto, face_cx)
        if itens:
            pags = _paginas_comentarios(itens)
            return [{"t": "comentarios", "n": 8, "origem": "trello",
                     "titulo": titulo + (" (cont.)" if k else ""),
                     "sub": "",
                     "itens": p} for k, p in enumerate(pags)]
    com = slide_comentarios(c, m, ano)
    return [oculto(com) if com["t"] == "pendente" else com]


def slide_comentarios(c, m, ano):
    """S8 — comentários do MÊS do deck.

    Era `VARIAÇÕES YTD JAN–<mês>`, e entrava logo depois do DRE acumulado: quem
    escrevia o conteúdo comentava o acumulado do ano, porque era o que o slide
    anterior mostrava. O deck é mensal — o comentário acompanha o mês, e por isso
    o slide agora fica junto do bloco mensal (resumo, custos e despesas do mês)."""
    itens = c.get("comentarios") or []
    titulo = f"COMENTÁRIOS — {MESES[m-1].upper()} {ano}"
    if not itens:
        return pend(8, titulo, "Principais destaques do mês por categoria",
                    "_docs/comite_conteudo.json → comentarios", FALTA_CONTEUDO,
                    edita="comentarios")
    return {"t": "comentarios", "n": 8, "titulo": titulo,
            "sub": "",
            "itens": itens}


def slide_pendencias(c, m, ano):
    """S03 — o que ficou combinado na apresentação ANTERIOR, em forma de lista de
    verificação. É o terceiro slide do relatório dela, logo depois da agenda."""
    ant = MESES[(m - 2) % 12].upper()
    titulo = f"PENDÊNCIAS DA APRESENTAÇÃO DE {ant}"
    itens = [x for x in (c.get("pendencias") or []) if str(x).strip()]
    # Sem pendência registrada o slide não existe: o relatório só o tem quando
    # ficou algo combinado (jul/26 sim, ago/26 não), e um "a escrever" oculto
    # só poluía o deck. Para escrever, o Editar do slide da agenda abre este
    # editor (deck.js) e o slide entra logo depois dela.
    if not itens:
        return None
    return {"t": "pendencias", "n": 3, "titulo": titulo, "itens": itens}




def _ordinal_expo(t: str) -> str:
    """'35° Exposição' -> '35ª Exposição' (exposição é feminino; o ° digitado
    é o grau, não o ordinal)."""
    return re.sub(r"(\d+)\s*[°º]\s*(?=EXPOSI|Exposi|exposi)", r"\1ª ", str(t or ""))


def _data_expo(t: str) -> str:
    """'06/04 a 12/04/2026' ou '24/09/2026 a 26/09/2026' -> '06 a 12/04/2026'."""
    t = " ".join(str(t or "").split())
    mm = re.fullmatch(r"(\d{1,2}/\d{2})/(\d{4}) a (\d{1,2}/\d{2})/(\d{4})", t)
    if mm and mm.group(2) == mm.group(4):
        t = f"{mm.group(1)} a {mm.group(3)}/{mm.group(4)}"
    mm = re.fullmatch(r"(\d{1,2})/(\d{2}) a (\d{1,2})/(\d{2})/(\d{4})", t)
    if mm and mm.group(2) == mm.group(4):
        t = f"{mm.group(1)} a {mm.group(3)}/{mm.group(4)}/{mm.group(5)}"
    return t


def _chave_expo(t: str) -> str:
    return _chave_dre(re.sub(r"(?i)^\s*RESULTADOS\s*[-—–]\s*", "", str(t or "")))


def premio_txt(t: str) -> str:
    """'1° Prêmio - Categoria Progênie de Mãe' -> '1º Prêmio — Categoria Progênie
    de Mãe'; 'Campeã De Marcha' -> 'Campeã de Marcha' (como o relatório escreve)."""
    t = " ".join(str(t or "").split())
    t = re.sub(r"(\d+)\s*[°º]\s*(?=Pr[êe]mio|PR[ÊE]MIO)", lambda mm: mm.group(1) + "º ", t)
    t = t.replace(" - ", " — ")
    return re.sub(r"(?<=\S) (De|Da|Do|Das|Dos|E)(?= )", lambda mm: " " + mm.group(1).lower(), t)


def expo_animais(animais: list) -> list:
    return [dict(a, premios=[premio_txt(x) for x in (a.get("premios") or [])]) for a in (animais or [])]


def expo_programacao(prog: list) -> list:
    """Linhas da programação como o relatório as escreve: ordinal, data curta,
    local vazio como travessão e sigla de estado em maiúscula. O conteúdo
    guardado no hub não muda — é só a apresentação (o deck.js faz o mesmo)."""
    out = []
    for r in prog:
        ev, dt, loc, st = (list(r) + ["", "", "", ""])[:4]
        loc = str(loc or "").strip()
        loc = loc.upper() if len(loc) == 2 else loc
        out.append([_ordinal_expo(ev), _data_expo(dt), loc or "—", st])
    return out


def expo_resultado(r: dict, prog: list) -> tuple:
    """Título com travessão e ordinal; sem subtítulo escrito, o da programação
    (data do evento) e a fonte, como no relatório."""
    tit = re.sub(r"^\s*RESULTADOS\s*[-–]\s*", "RESULTADOS — ", _ordinal_expo(r.get("titulo", "")), flags=re.I)
    sub = str(r.get("sub") or "").strip()
    if not sub:
        k = _chave_expo(tit)
        dt = next((_data_expo(p[1]) for p in prog if len(p) > 1 and _chave_expo(_ordinal_expo(p[0])) == k), "")
        sub = dt
    # a fonte não vai no slide; subtítulo escrito com ela perde o trecho
    return tit, re.sub(r"\s*·?\s*Fonte:.*$", "", sub)


def programacao_com_resultados(prog: list, res: list, todos, m, ano) -> list:
    """Evento que tem slide de resultado no mês tem de estar no calendário. O
    conteúdo de ago/26 trazia o resultado de Paracambi e a programação sem ela
    (está na de julho): volta com a linha do mês mais recente que a tinha, no
    lugar em que estava lá. Evento tirado da programação que NÃO tem resultado
    (Expo do Criador, jun→jul) continua fora."""
    tem = {_chave_expo(_ordinal_expo(r[0])) for r in prog if r}
    faltam = [_chave_expo(_ordinal_expo(r.get("titulo", ""))) for r in res]
    faltam = [k for k in faltam if k and k not in tem]
    out = [list(r) for r in prog]
    for k in faltam:
        for mm in range(m - 1, 0, -1):
            ant = ((todos.get(f"{ano}-{mm:02d}", {}).get("exposicoes") or {}).get("programacao")) or []
            chaves = [_chave_expo(_ordinal_expo(r[0])) for r in ant]
            if k not in chaves:
                continue
            i = chaves.index(k)
            # entra logo depois do evento que o precedia lá, se ele está aqui
            antes = next((chaves[j] for j in range(i - 1, -1, -1)
                          if chaves[j] in {_chave_expo(_ordinal_expo(x[0])) for x in out}), None)
            pos = 0 if antes is None else 1 + next(n for n, x in enumerate(out)
                                                   if _chave_expo(_ordinal_expo(x[0])) == antes)
            out.insert(pos, list(ant[i]))
            break
    return out


# Exposições e premiações vêm do SGPG (aba SGPG do hub, tabelas sgpg_exposicao e
# sgpg_premiacao) a partir de agosto/2026 — o registro foi montado com o conteúdo
# daquele mês. Os decks anteriores seguem com o que foi digitado no conteúdo do
# comitê: o SGPG só guarda o status de HOJE (a Nacional sairia "Realizada" no deck
# de junho, que a mostrava como "Próxima") e mês fechado não muda.
SGPG_DESDE = "2026-08"
FALTA_SGPG = "registre as exposições do ano no SGPG (aba SGPG do hub)"


def le_sgpg():
    """{"expos": [...], "premios": [...]} das tabelas do SGPG, ou None se o banco não
    responder — aí o deck cai no conteúdo do comitê, como antes do SGPG."""
    url, key = _supabase_env()
    if not url:
        return None
    h = {"apikey": key, "Authorization": f"Bearer {key}"}
    try:
        e = requests.get(f"{url}/rest/v1/sgpg_exposicao?select=*&order=inicio", headers=h, timeout=15)
        p = requests.get(f"{url}/rest/v1/sgpg_premiacao?select=*&order=exposicao_id,ordem",
                         headers=h, timeout=15)
        e.raise_for_status()
        p.raise_for_status()
    except Exception as exc:
        aviso(f"SGPG indisponível ({exc!r}) — exposições do deck saem do conteúdo do comitê")
        return None
    expos, premios = e.json(), p.json()
    quando = max([x.get("alterado_em") or "" for x in expos + premios] or [""]) or None
    _registra_remoto("exposições e premiações (SGPG)", "sgpg_exposicao · sgpg_premiacao",
                     "Supabase › tabelas sgpg_exposicao e sgpg_premiacao (aba SGPG do hub)", quando)
    return {"expos": expos, "premios": premios}


def periodo_sgpg(e: dict) -> str:
    """Datas como o relatório escreve: 'Junho/2026', '24/09/2026', '06 a 12/04/2026',
    '25/04 a 02/05/2026' (a mesma regra da tela do SGPG)."""
    i, f = date.fromisoformat(e["inicio"]), date.fromisoformat(e["fim"])
    if e.get("so_mes"):
        return f"{MESES[i.month - 1]}/{i.year}"
    if i == f:
        return f"{i:%d/%m/%Y}"
    if (i.year, i.month) == (f.year, f.month):
        return f"{i:%d} a {f:%d/%m/%Y}"
    if i.year == f.year:
        return f"{i:%d/%m} a {f:%d/%m/%Y}"
    return f"{i:%d/%m/%Y} a {f:%d/%m/%Y}"


def exposicoes_sgpg(sg: dict, ano: int, m: int) -> dict:
    """O registro do SGPG no formato do conteúdo do comitê ({programacao, resultados}),
    para o resto do caminho (expo_programacao, expo_resultado) não mudar.

    Programação: as exposições do ano, na ordem das datas — inclusive as que ainda vão
    acontecer. Resultados: as realizadas até o fim do mês do deck que têm premiação,
    uma linha por prêmio, como o haras escrevia."""
    fim_mes = date(ano, m, calendar.monthrange(ano, m)[1]).isoformat()
    do_ano = [e for e in sg["expos"] if e["inicio"][:4] == str(ano)]
    prog = [[e["nome"], periodo_sgpg(e), e.get("local") or "", e["status"]] for e in do_ano]
    res = []
    for e in do_ano:
        ps = [p for p in sg["premios"] if p["exposicao_id"] == e["id"]]
        if e["status"] != "Realizada" or not ps or e["inicio"] > fim_mes:
            continue
        res.append({"titulo": f"RESULTADOS — {e['nome'].upper()}", "sub": periodo_sgpg(e),
                    "animais": [{"nome": p["animal"], "premios": [p["premio"]]} for p in ps]})
    return {"programacao": prog, "resultados": res}


def slides_exposicoes(c, ano, todos=None, m=None, sg=None):
    do_sgpg = bool(m) and f"{ano}-{m:02d}" >= SGPG_DESDE and sg is not None
    exp = exposicoes_sgpg(sg, ano, m) if do_sgpg else (c.get("exposicoes") or {})
    prog, res = exp.get("programacao") or [], exp.get("resultados") or []
    if not do_sgpg and todos is not None and m and prog:
        prog = programacao_com_resultados(prog, res, todos, m, ano)
    fonte = "SGPG › Exposições e premiações" if do_sgpg else "comite_conteudo → exposicoes"
    motivo = FALTA_SGPG if do_sgpg else FALTA_CONTEUDO
    out = []
    if prog:
        out.append({"t": "tabela", "n": 23, "titulo": f"EXPOSIÇÕES {ano} — PROGRAMAÇÃO",
                    "sub": "",
                    "cols": ["EVENTO", "DATA", "LOCAL", "STATUS"], "rows": expo_programacao(prog)})
    else:
        out.append(pend(23, f"EXPOSIÇÕES {ano} — PROGRAMAÇÃO", "Calendário de participações",
                        fonte, motivo))
    if res:
        for k, r in enumerate(res):
            tit, sub = expo_resultado(r, prog)
            out.append({"t": "resultados", "n": 24 + k, "titulo": tit, "sub": sub,
                        "animais": expo_animais(r["animais"])})
    else:
        out.append(pend(24, "RESULTADOS DAS EXPOSIÇÕES", "Animais, títulos e colocações",
                        fonte, motivo))
    return out


def _mes_do_rotulo(rot):
    """'Jul', 'Julho', 'JULHO' -> 7."""
    k = _chave_dre(rot)[:3]
    return next((i + 1 for i, a in enumerate(ABR) if _chave_dre(a) == k), None)


def manejo_historico(todos, m, ano) -> dict:
    """{mês: texto} de janeiro até o mês do deck, juntando o conteúdo de TODOS os
    meses: quem escreve o de agosto só lista julho e agosto, e o histórico do
    semestre anterior está no conteúdo de junho/julho. Mês repetido vale o texto
    do conteúdo mais recente."""
    por_mes = {}
    for k in range(1, m + 1):
        for par in (todos.get(f"{ano}-{k:02d}", {}).get("manejo") or []):
            if not par or len(par) < 2:
                continue
            n, t = _mes_do_rotulo(par[0]), str(par[1] or "").strip()
            if n and n <= m and t:
                por_mes[n] = t
    return por_mes


def slides_manejo(todos, m, ano):
    """S38 — um slide por semestre, com o histórico inteiro (o haras pediu em
    set/2026: agosto só mostrava jul e ago). O mês do deck vai na faixa dourada.
    O deck.js remonta com a mesma regra quando o conteúdo muda ao vivo."""
    hist = manejo_historico(todos, m, ano)
    if not hist:
        return [pend(38, "MANEJO — PONTOS DE MELHORIA E DECISÕES", "Histórico de intervenções",
                     "_docs/comite_conteudo.json → manejo", FALTA_CONTEUDO, edita="manejo")]
    out = []
    for sem, (a, b) in enumerate(((1, 6), (7, 12)), 1):
        fim = min(b, m)
        ks = [k for k in range(a, fim + 1) if k in hist]
        if not ks:
            continue
        out.append({"t": "manejo", "n": 38, "titulo": "MANEJO — PONTOS DE MELHORIA E DECISÕES",
                    "sub": f"{ABR[a-1] if a == fim else ABR[a-1] + '–' + ABR[fim-1]} {ano}  ·  {sem}º semestre",
                    "itens": [[ABR[k - 1], hist[k]] for k in ks],
                    "atual": ABR[m - 1] if a <= m <= b else ""})
    return out


# Fotos do mês, como o haras as manda: na pasta do mês do comitê, junto da ata
# ('ATA & APRESENTACOES MENSAIS/2026/09) SETEMBRO'), arquivos do WhatsApp. Até
# out/2026 era uma pasta FOTOS única por ano, separada pela data do nome.
FOTOS_DIR_BASE = DRIVE_ROOT / "ATA & APRESENTACOES MENSAIS"   # /<ano>/<MM>) <MÊS>
FOTO_EXTS = (".jpeg", ".jpg", ".png")
VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".webm")

# 6 fotos por slide: mais que isso e cada foto vira selo; menos, sobra tela.
FOTOS_POR_SLIDE = 6


def _em_slides(itens: list) -> list[list]:
    """Divide as fotos em slides de no máximo FOTOS_POR_SLIDE, do tamanho mais
    parecido possível: 7 viram 4 + 3. De 6 em 6 a sobra ficava sozinha no último
    slide (setembro/2026: o vídeo isolado no 2/2). O deck.js reparte igual."""
    n = -(-len(itens) // FOTOS_POR_SLIDE)
    base, resto = divmod(len(itens), n) if n else (0, 0)
    out, i = [], 0
    for k in range(n):
        t = base + (k < resto)
        out.append(itens[i:i + t])
        i += t
    return out


# Grade por quantidade, porque o último slide raramente fecha com 6 — e julho de 2026
# tem UMA foto no mês. Com as 3 colunas fixas de antes, essa foto virava uma tira de
# 1/3 de largura no canto. A grade vai no spec, e não em cada renderizador, para o
# HTML e o PPTX não divergirem.
GRADE_FOTOS = {1: (1, 1), 2: (2, 1), 3: (3, 1), 4: (2, 2), 5: (3, 2), 6: (3, 2)}

# "WhatsApp Image 2026-06-19 at 14.31.07 (2).jpeg": o WhatsApp tira o EXIF, então a
# ordem das fotos sai da data e hora do nome. Essa data marca o ENCAMINHAMENTO
# (setembro/2026 chegou toda em 21/10), por isso não decide o mês: o mês é a pasta.
_RE_FOTO_DT = re.compile(r"(20\d\d)-(\d\d)-(\d\d)(?:\D+(\d\d)\.(\d\d)\.(\d\d))?")


def _foto_quando(p: Path) -> datetime:
    """Data do nome; sem data no nome, o mtime do arquivo."""
    m = _RE_FOTO_DT.search(p.name)
    if not m:
        return datetime.fromtimestamp(p.stat().st_mtime)
    a, s_, d, hh, mm, ss = m.groups()
    return datetime(int(a), int(s_), int(d), int(hh or 0), int(mm or 0), int(ss or 0))


def _pasta_fotos(ano: int, mes: int) -> Path:
    """'ATA & APRESENTACOES MENSAIS/<ano>/09) SETEMBRO'. Casa pelo número do mês,
    não pelo nome ('03) MARÇO' com ou sem acento). Sem a pasta, devolve o caminho
    esperado, que é o que o pendente mostra."""
    raiz = FOTOS_DIR_BASE / str(ano)
    if raiz.is_dir():
        for d in sorted(raiz.iterdir()):
            if d.is_dir() and re.match(rf"0*{mes}\)", d.name.strip()):
                return d
    return raiz / f"{mes:02d}) {MESES[mes - 1].upper()}"


def _fotos_do_mes(ano: int, mes: int) -> list[Path]:
    """Todas as fotos da pasta do mês, em ordem de envio. A pasta já é a seleção
    do haras para o comitê (julho/2026: 49 na pasta, 47 no deck oficial), então
    não há cota. Só sai repetição: arquivo byte-idêntico reenviado é uma foto só.
    Vídeo fica de fora daqui: entra pelo importa_fotos_da_pasta."""
    pasta = _pasta_fotos(ano, mes)
    if not pasta.is_dir():
        return []
    arquivos = sorted((p for p in pasta.rglob("*") if p.is_file()), key=_foto_quando)
    por_hash: dict[str, Path] = {}
    for p in arquivos:
        if p.suffix.lower() in FOTO_EXTS:
            por_hash.setdefault(hashlib.md5(p.read_bytes()).hexdigest(), p)
    return list(por_hash.values())
# As fotos NAO ficam no repo (publico) nem no site (publico): entram embutidas no
# spec.json, que sai pelo bucket privado. Cru sao 12 MB em 28 arquivos; reduzidas
# pro tamanho em que o deck as mostra (6 por slide, ~1/3 de tela) dao ~2 MB.
FOTO_LADO_MAX = 760
FOTO_QUALIDADE = 68


def _foto_reduzida(caminho: Path) -> bytes | None:
    """JPEG no tamanho em que o deck mostra a foto. None se não der pra ler."""
    try:
        from PIL import Image
    except ImportError:
        print("  [fotos] Pillow ausente (pip install Pillow) — fotos ficam de fora")
        return None
    try:
        im = Image.open(caminho)
        im.thumbnail((FOTO_LADO_MAX, FOTO_LADO_MAX))
        if im.mode != "RGB":
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=FOTO_QUALIDADE, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        print(f"  [fotos] {caminho.name}: {exc!r}")
        return None


def _foto_embutida(caminho: Path) -> str | None:
    """Foto como data URI reduzida. None se nao der pra ler — slide vira pendencia
    em vez de imagem quebrada, que e o que acontecia com caminho relativo depois
    que as fotos sairam do repo."""
    dados = _foto_reduzida(caminho)
    return "data:image/jpeg;base64," + base64.b64encode(dados).decode() if dados else None


def _foto_do_bucket(path: str) -> str | None:
    """Foto já reduzida (upload/edição pelo hub sempre grava otimizada — ver
    tools/migrar_comite_conteudo.py e o upload do próprio hub) — baixa e
    embute direto, sem passar pelo PIL de novo."""
    url, key = _supabase_env()
    if not url:
        return None
    try:
        r = requests.get(f"{url}/storage/v1/object/comite-fotos/{path}",
                          headers={"apikey": key, "Authorization": f"Bearer {key}"}, timeout=15)
        r.raise_for_status()
        return "data:image/jpeg;base64," + base64.b64encode(r.content).decode()
    except Exception as exc:
        print(f"  [fotos] bucket {path}: {exc!r}")
        return None


def _item_foto(uri: str, video: str | None = None) -> dict:
    """Item da grade com a proporção da imagem. O relatório mostra a foto INTEIRA
    (sem recorte, cada uma na sua proporção, lado a lado ocupando a altura), e o
    layout só consegue fazer isso sabendo largura e altura de cada uma."""
    w = h = None
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1])))
        w, h = im.size
    except Exception:
        pass
    d = {"img": uri, "w": w, "h": h}
    if video:
        d["video"] = video
    return d


# path no formato "AAAA-MM/arquivo.jpg" = veio do Supabase (comite_conteudo,
# tools/migrar_comite_conteudo.py ou upload pelo hub). Formato antigo local
# ("fotos/arquivo.jpg", só em conteúdo ainda não migrado) lê do disco.
_RE_PATH_BUCKET = re.compile(r"^\d{4}-\d{2}/")

# Vídeo entra na mesma grade das fotos, mas o que se embute no spec é o POSTER
# (`<path>.poster.jpg`, gravado junto no upload) — nunca o arquivo: um mp4 em
# base64 no spec.js deixaria o deck impossível de carregar. O item vira
# {"img": <poster>, "video": <path>}; o deck monta o link a partir do path.
_RE_VIDEO = re.compile(r"\.(mp4|webm|mov|m4v|ogv)$", re.I)


# A pasta do mês alimenta o conteúdo do hub (04/11/2026). Até então o conteúdo
# mandava e a pasta só valia com ele vazio: a Ana deu tema às fotos de setembro no
# editor, e o telhado da casa e os troféus, postos na pasta depois, sumiram do deck.
# Agora o arquivo da pasta que ainda não subiu para o bucket do mês sobe e entra
# num grupo novo, sem tema, que o editor mostra para o haras dar tema e separar.
# "Já subiu" se vê pelo bucket e não pelo conteúdo: foto tirada no editor continua
# no bucket e não volta. Meses antes de setembro/2026 ficam de fora: o conteúdo
# deles veio do PPTX oficial, com outros nomes, e a pasta inteira entraria em dobro.
IMPORTA_PASTA_DESDE = "2026-09"
LIMITE_VIDEO = 50 * 1024 * 1024        # teto do Storage, o mesmo do editor
TIPO_VIDEO = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
              ".webm": "video/webm"}


def _nome_no_bucket(nome: str) -> str:
    """O nome como o editor grava (deck.js, sobeFoto), sem o prefixo de ms."""
    return re.sub(r"[^\w.-]", "_", nome)


def _poster_do_video(caminho: Path) -> bytes | None:
    """Frame de 0,6 s, como o editor faz. Precisa do ffmpeg do imageio-ffmpeg, que
    a Azure não tem: lá o vídeo sobe sem capa, e a capa se põe no editor."""
    try:
        import imageio_ffmpeg
    except ImportError:
        return None
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        saida = Path(tmp) / "poster.jpg"
        r = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-ss", "0.6", "-i", str(caminho),
                            "-frames:v", "1", "-vf", "scale='min(832,iw)':-2", "-q:v", "4", str(saida)],
                           capture_output=True)
        return saida.read_bytes() if r.returncode == 0 and saida.exists() else None


def importa_fotos_da_pasta(conteudo: dict, ano: int, m: int) -> None:
    mes = f"{ano}-{m:02d}"
    pasta = _pasta_fotos(ano, m)
    url, key = _supabase_env()
    if mes < IMPORTA_PASTA_DESDE or not url or not pasta.is_dir():
        return
    H = {"apikey": key, "Authorization": f"Bearer {key}"}
    try:
        r = requests.post(f"{url}/storage/v1/object/list/comite-fotos", headers=H,
                          json={"prefix": mes, "limit": 1000, "offset": 0}, timeout=30)
        r.raise_for_status()
        no_bucket = {re.sub(r"^\d+_", "", o["name"]) for o in r.json()}
    except Exception as exc:
        print(f"  [fotos] {mes}: não li o bucket ({exc!r}) — pasta não importada")
        return
    videos = [p for p in pasta.rglob("*") if p.is_file() and p.suffix.lower() in TIPO_VIDEO]
    novos = sorted((p for p in _fotos_do_mes(ano, m) + videos
                    if _nome_no_bucket(p.name) not in no_bucket), key=_foto_quando)
    if not novos:
        return

    def sobe(path, dados, tipo):
        try:
            requests.post(f"{url}/storage/v1/object/comite-fotos/{path}",
                          headers={**H, "Content-Type": tipo, "x-upsert": "true"},
                          data=dados, timeout=120).raise_for_status()
            return True
        except Exception as exc:
            print(f"  [fotos] {path}: não subiu ({exc!r})")
            return False

    subidos = []
    for p in novos:
        path = f"{mes}/{int(datetime.now().timestamp() * 1000)}_{_nome_no_bucket(p.name)}"
        if p.suffix.lower() in TIPO_VIDEO:
            if p.stat().st_size > LIMITE_VIDEO:
                print(f"  [fotos] {p.name}: vídeo acima de 50 MB, suba um trecho pelo editor")
                continue
            if not sobe(path, p.read_bytes(), TIPO_VIDEO[p.suffix.lower()]):
                continue
            poster = _poster_do_video(p)
            if not (poster and sobe(path + ".poster.jpg", poster, "image/jpeg")):
                print(f"  [fotos] {p.name}: subiu sem capa — ponha a capa no editor")
        else:
            dados = _foto_reduzida(p)
            if not (dados and sobe(path, dados, "image/jpeg")):
                continue
        subidos.append(path)
    if not subidos:
        return

    # relê a linha agora, não a do início do build: quem salvou o editor no meio
    # não perde o que gravou
    try:
        r = requests.get(f"{url}/rest/v1/comite_conteudo?mes=eq.{mes}&select=fotos",
                         headers=H, timeout=30)
        r.raise_for_status()
        atuais = (r.json() or [{}])[0].get("fotos") or []
        if atuais and isinstance(atuais[0], str):
            atuais = [{"tema": "", "arquivos": atuais}]
        fotos = atuais + [{"tema": "", "arquivos": subidos}]
        requests.post(f"{url}/rest/v1/comite_conteudo?on_conflict=mes",
                      headers={**H, "Content-Type": "application/json",
                               "Prefer": "resolution=merge-duplicates,return=minimal"},
                      json={"mes": mes, "fotos": fotos}, timeout=30).raise_for_status()
    except Exception as exc:
        # sem gravar no conteúdo, tira do bucket: senão a próxima rodada acha que
        # já subiu e o arquivo nunca entra
        print(f"  [fotos] {mes}: o conteúdo não gravou ({exc!r}) — desfazendo o upload")
        alvos = subidos + [x + ".poster.jpg" for x in subidos if _RE_VIDEO.search(x)]
        requests.delete(f"{url}/storage/v1/object/comite-fotos", headers=H,
                        json={"prefixes": alvos}, timeout=30)
        return
    conteudo.setdefault(mes, {})["fotos"] = fotos
    print(f"  [fotos] {MESES[m-1]}: {len(subidos)} arquivo(s) novo(s) da pasta entraram "
          f"no conteúdo, num grupo sem tema")


def tema_foto(t: str) -> str:
    """Tema digitado em caixa alta ('POÇO LUISINHO') sai como título ('Poço
    Luisinho'), como o relatório escreve; o que já vem em caixa mista fica."""
    t = " ".join(str(t or "").split())
    return titulo_pt(t) if t and t == t.upper() else t


def _fotos_grupo_por_tema(grupos, m, ano):
    """Um ou mais slides por TEMA, igual ao deck oficial — 'Obras e melhorias
    realizadas · Banqueta' com 1-6 fotos, nunca misturando tema no mesmo slide.
    Tema com mais de FOTOS_POR_SLIDE vira '(1/2)' só dentro dele mesmo."""
    out = []
    for g in grupos:
        tema, arquivos = g.get("tema") or "", g.get("arquivos") or []
        embutidas = []
        for f in arquivos:
            if _RE_VIDEO.search(f):
                # sem poster o item ficaria sem nada pra mostrar no slide baked;
                # o conteúdo ao vivo ainda o resgata com a marca de play
                poster = _foto_do_bucket(f + ".poster.jpg") if _RE_PATH_BUCKET.match(f) else None
                if poster:
                    embutidas.append(_item_foto(poster, f))
                continue
            uri = _foto_do_bucket(f) if _RE_PATH_BUCKET.match(f) else _foto_embutida(OUT / f)
            if uri:
                embutidas.append(_item_foto(uri))
        if not embutidas:
            continue
        blocos = _em_slides(embutidas)
        n = len(blocos)
        for k, bloco in enumerate(blocos):
            cols, rows = GRADE_FOTOS[len(bloco)]
            sub = tema_foto(tema) if tema else ""
            if n > 1:
                sub = f"{sub} ({k+1}/{n})" if sub else f"{k+1}/{n}"
            out.append({"t": "fotos", "n": 39, "titulo": "MANEJO — FOTOS E REGISTROS",
                        "sub": sub, "grade": [cols, rows], "fotos": bloco})
    return out


def slides_fotos(c, m, ano):
    """Fotos do mês pedido. Sem herdar mês anterior — é isso que estava errado.

    `c` é o conteúdo do mês, e o resolvedor dele cai no mês anterior mais recente
    quando o pedido não existe. Para texto isso é razoável (o histórico de manejo é
    cumulativo); para foto, não: o deck de janeiro saía com as fotos de junho.

    Ordem de fonte, ao contrário do dashboard semanal:
      1. comite_conteudo.json — extraído do PRÓPRIO deck oficial daquele mês
         (tools/extrair_conteudo.py), com o agrupamento por TEMA que o comitê usa.
      2. pasta do mês no Drive (ATA & APRESENTACOES MENSAIS/<ano>/09) SETEMBRO),
         só sem o banco: com ele, o importa_fotos_da_pasta já pôs a pasta no
         conteúdo antes de chegar aqui."""
    legado = c.get("fotos") or []
    if legado and isinstance(legado[0], dict):
        # formato novo: [{tema, arquivos}], vindo do Supabase (hub) ou extraído
        # do PPTX oficial do mês
        out = _fotos_grupo_por_tema(legado, m, ano)
        if out:
            _registra_conteudo("fotos do mês", f"{ano}-{m:02d}")
            n_fotos = sum(len(g["fotos"]) for g in out)
            print(f"  [fotos] {MESES[m-1]}: {n_fotos} fotos em "
                  f"{len({g['sub'].split(' (')[0] for g in out})} temas "
                  f"(comite_conteudo.json)")
            return out
    if legado and isinstance(legado[0], str) and _RE_PATH_BUCKET.match(legado[0]):
        # lista solta MAS já migrada pro Supabase (junho/2026, formato antigo
        # sem tema — ver tools/migrar_comite_conteudo.py): trata como 1 grupo
        # sem tema, mesmo caminho do formato novo (baixa do bucket).
        out = _fotos_grupo_por_tema([{"tema": "", "arquivos": legado}], m, ano)
        if out:
            _registra_conteudo("fotos do mês", f"{ano}-{m:02d}")
            n_fotos = sum(len(g["fotos"]) for g in out)
            print(f"  [fotos] {MESES[m-1]}: {n_fotos} fotos (comite_conteudo.json, sem tema)")
            return out

    caminhos = _fotos_do_mes(ano, m)
    fonte = _pasta_fotos(ano, m)
    if caminhos:
        _registra("fotos do mês", fonte)
    else:
        # legado antigo local (pré-migração): lista solta de arquivos, sem
        # tema, ainda apontando pro disco (não pro bucket).
        caminhos = [OUT / f for f in legado if isinstance(f, str)]
        if caminhos:
            print(f"  [fotos] {MESES[m-1]}: pasta do Drive sem foto, usando as "
                  f"{len(caminhos)} do comite_conteudo.json (formato antigo, sem tema)")
    if not caminhos:
        # `edita`: sem ele o Editar fica apagado justo no slide vazio, e a foto
        # subida pelo hub ia para o fim do deck em vez de tomar o lugar deste
        # (setembro/2026: as fotos acabaram numa pasta do Drive)
        return [pend(39, "MANEJO — FOTOS E REGISTROS", f"Registros de {MESES[m-1]}",
                     caminho_curto(fonte), "nenhuma foto na pasta do mês", edita="fotos")]
    # troca o caminho pela imagem embutida; some quem nao carregou
    embutidas, kb = [], 0
    for f in caminhos:
        uri = _foto_embutida(f)
        if uri:
            embutidas.append(_item_foto(uri))
            kb += len(uri) // 1024
    if not embutidas:
        return [pend(39, "MANEJO — FOTOS E REGISTROS", f"Registros de {MESES[m-1]}",
                     caminho_curto(fonte), "nenhuma das fotos do mês pôde ser lida", edita="fotos")]
    print(f"  [fotos] {MESES[m-1]}: {len(embutidas)} de {len(caminhos)} "
          f"({kb // 1024 or 1} MB) — pasta {fonte.name}")
    blocos = _em_slides(embutidas)
    n = len(blocos)
    out = []
    for k, bloco in enumerate(blocos):
        cols, rows = GRADE_FOTOS[len(bloco)]
        out.append({"t": "fotos", "n": 39, "titulo": "MANEJO — FOTOS E REGISTROS",
                    "sub": f"{k+1}/{n}" if n > 1 else "",
                    "grade": [cols, rows], "fotos": bloco})
    return out


# ==================================================================== deck
def divisor(n, titulo, sub):
    return {"t": "divisor", "n": n, "titulo": titulo, "sub": sub}


# Contratos de embrião: a linha tem altura fixa (LINHA_CONTRATO no layout.js,
# a do slide de 16 contratos) e cabem 16 por slide; passou disso, continua
# noutro slide, dividindo por igual.
MAX_CONTRATOS = 16


def divide_contratos(slide):
    rows = slide.get("rows") or []
    if len(rows) <= MAX_CONTRATOS:
        return [slide]
    n = (len(rows) + MAX_CONTRATOS - 1) // MAX_CONTRATOS
    passo = (len(rows) + n - 1) // n
    return [dict(slide, rows=rows[k * passo:(k + 1) * passo],
                 titulo=f"{slide['titulo']} ({k + 1}/{n})") for k in range(n)]


# ------------------------------------- gráfico do DRE do hub do P&C
# O card "Orçado × Realizado por ano" do painel DRE do P&C, no deck, um slide por
# natureza (modelo Competência, acumulado jan–mês de cada ano), no mensal e no
# trimestral, depois da análise de despesas do acumulado (pedidos do Arthur,
# 14/10/2026). Os anos são todos os da base. Até 2023 o DRE chamava as linhas de
# outro jeito ("RECEITA BRUTA", "CUSTOS INDIRETOS E DESPESAS"); o primeiro nome da
# lista que existir no ano é o que vale.
GRAFICO_DRE = [("Receita Bruta", ["RECEITA OPERACIONAL BRUTA", "RECEITA BRUTA"]),
               ("Custos e Despesas", ["CUSTOS E DESPESAS OPERACIONAIS", "CUSTOS INDIRETOS E DESPESAS"]),
               ("Investimentos", ["INVESTIMENTOS"])]
# Receita bruta de 2022 e 2023 = Receita Bruta − Reavaliação do Plantel − Ativos
# Biológicos (pedido do Arthur, 09/11/2026, por questões conceituais). Até 2023 o DRE
# punha as duas dentro da receita bruta; de 2024 em diante ficam fora. Mesma regra do
# card do hub do P&C (LuxorP&CHub/tools/build_data.py, _rb_sem_avaliacao). Só os
# subtotais: REAVALIAÇÃO DA TROPA é a linha de dentro do subtotal Reavaliação do
# Plantel, com o mesmo valor — descontar os dois tiraria duas vezes.
RB_SEM_AVALIACAO_ANOS = (2022, 2023)


def _desconto_avaliacao(df, chave, a) -> tuple[float, float]:
    """(orçado, realizado) de Ativos Biológicos + Reavaliação do Plantel no ano `a`."""
    tira = (df["ano"] == a) & (chave.str.startswith("ATIVOSBIOLOGIC")
                                | (chave == "REAVALIACAODOPLANTEL"))
    o = r = 0.0
    for _, g in df[tira].groupby(chave[tira]):
        go = g["Orçado YTD"].map(lambda x: num(x) or 0.0)
        gr = g["Realizado YTD"].map(lambda x: num(x) or 0.0)
        i = (go.abs() + gr.abs()).idxmax()       # mesmo critério da linha da receita
        o, r = o + float(go[i]), r + float(gr[i])
    return o, r


# Os mesmos gráficos para a CASA (pedido do Arthur, 09/11/2026), com os grupos do slide
# da Casa: Receita Bruta, Despesas Gerais e Investimentos. FPG só tem o modelo Caixa
# (2023 em diante), o mesmo dos slides 13 e 14.
#  - Receita Bruta: 'RECEITA TOTAL - CAIXA' até 2025 (locação + financeira), 'RECEITA
#    OPERACIONAL - BRUTA' em 2026.
#  - Despesas Gerais não tem subtotal confiável na base: 'DESPESAS - GERAIS' some em
#    2026 e em 2025 é outra coisa (0 / −54 mil). Sai pela conta do próprio slide da
#    Casa, Resultado Operacional − Receita Líquida (fluxo antes dos investimentos menos
#    receita líquida), que bate com o subtotal impresso em 2023, 2025 e 2026. Em 2024 o
#    realizado dá −1.073 mil contra −863 mil do subtotal daquele ano.
#  Termo = (sinal, nomes): soma com sinal, e o primeiro nome que existir no ano vale.
GRAFICO_DRE_CASA = [
    ("Receita Bruta", [(1, ["RECEITA OPERACIONAL - BRUTA", "RECEITA TOTAL - CAIXA"])]),
    ("Despesas Gerais", [(1, ["FLUXO DE CAIXA ANTES DOS INVESTIMENTOS"]),
                         (-1, ["RECEITA LIQUIDA - LOCAÇÃO"])]),
    ("Investimentos", [(1, ["INVESTIMENTOS"])]),
]
GRAFICOS_DRE = {
    "HPG": {"modelo": "Competência", "rotulo": "HARAS COMPETÊNCIA", "n": 7,
            "naturezas": [(rot, [(1, nomes)]) for rot, nomes in GRAFICO_DRE]},
    "FPG": {"modelo": "Caixa", "rotulo": "CASA/FPG", "n": 14, "naturezas": GRAFICO_DRE_CASA},
}


# ------------------------------------------------ plantel médio por ano (dre_anos)
# Pedido do Arthur (30/11/2026): em todos os slides de orçado × realizado por ano, o
# plantel médio de cada ano — Fazenda + Arrendamento, plantel + receptoras (o "Plantel
# + receptoras" da aba Plantel › Visualização de dados), com DE TERCEIRO da fazenda e
# do arrendamento (headcount_de). A janela é a das barras, Jan–mês do deck; nos anos
# fechados vai junto a média ano, dos 12 fechamentos. A série começa em
# jan/2024 (build_headcount_mensal.INICIO): ano sem todos os meses fica sem número —
# média de meio ano passaria por média do ano.
LOCAIS_PLANTEL_MEDIO = ("FAZENDA", "ARRENDAMENTO")
_hc_serie_memo: dict | None = None


def _serie_headcount() -> dict:
    """{'AAAA-MM': {'locais': ...}} — a série da Visualização de dados. Na Azure não há
    arquivo local (bases/ é gitignored): vem a publicada no bucket."""
    global _hc_serie_memo
    if _hc_serie_memo is not None:
        return _hc_serie_memo
    f = REPO / "bases" / "plantel_headcount.json"
    meses: dict = {}
    try:
        if not f.exists():
            import publish_hub
            url, key = publish_hub.env()
            if url:
                publish_hub.baixa(url, key, "plantel.headcount.json", f)
        if f.exists():
            meses = json.loads(f.read_text(encoding="utf-8")).get("meses") or {}
    except Exception as exc:
        print(f"  [plantel médio] sem a série de headcount ({exc!r})")
    _hc_serie_memo = meses
    return meses


def _hc_fazenda_arrendamento(a: int, k: int) -> int | None:
    """Fazenda + Arrendamento (animais + receptoras) no fechamento do mês. Mês que a
    série ainda não tem (o do deck, antes de o pipeline publicá-la) é contado aqui,
    com a mesma função da série."""
    serie = _serie_headcount()
    reg = serie.get(f"{a}-{k:02d}")
    if reg is None:
        try:
            import build_headcount_mensal as bh
            # antes do início da série não se conta: é onde o nome do fechamento
            # deixa de dizer o mês (ver build_headcount_mensal.INICIO)
            reg = bh.conta(a, k) if (a, k) >= bh.INICIO else None
        except Exception as exc:
            print(f"  [plantel médio] {a}-{k:02d} sem contagem ({exc!r})")
            reg = None
        serie[f"{a}-{k:02d}"] = reg
    if not reg:
        return None
    loc = reg.get("locais") or {}
    return sum(int((loc.get(l) or {}).get("animais", 0)) + int((loc.get(l) or {}).get("receptoras", 0))
               for l in LOCAIS_PLANTEL_MEDIO)


def plantel_medio(a: int, ate: int) -> float | None:
    """Média de Jan a `ate` do ano `a`; None se falta algum mês."""
    vals = [_hc_fazenda_arrendamento(a, k) for k in range(1, ate + 1)]
    if any(v is None for v in vals):
        return None
    return round(sum(vals) / len(vals), 1)


def slides_grafico_dre(ano: int, m: int, cc: str = "HPG") -> list:
    cfg = GRAFICOS_DRE[cc]
    titulo = lambda rot: f"{cfg['rotulo']} — ORÇADO × REALIZADO POR ANO — {rot.upper()}"
    sub = f"Acumulado Jan–{ABR[m-1]} de cada ano"
    n = cfg["n"]
    h = le_historico()
    if not h:
        return [pend(n, titulo(r), sub, "DRE_Historico.xlsx", "base do DRE não encontrada")
                for r, _ in cfg["naturezas"]]
    y = h["ytd"]
    hpg = y[(y["Centro de Custo"] == cc) & (y["Modelo"] == cfg["modelo"]) & (y["ano"] <= ano)]
    faixa = hpg[hpg["Acumulado"] == f"{m:02d}-Jan a {ABR[m-1]}"]
    anos = sorted(int(a) for a in faixa["ano"].unique())
    _ch = lambda d: d["Natureza de Lançamento"].map(lambda x: _chave_dre(x) if isinstance(x, str) else "")
    df = faixa[faixa["É Subtotal"].astype(bool)]
    chave = _ch(df)
    # ANO COMPLETO dos anos anteriores (pedido do Arthur, 09/11/2026): a barra continua
    # sendo o acumulado Jan–mês, e o ano fechado entra atrás dela, tracejado — orçado e
    # realizado. O ano do deck não tem (ainda não acabou), e no deck de dezembro o
    # acumulado JÁ é o ano completo.
    if m < 12:
        dfa = hpg[(hpg["Acumulado"] == "12-Jan a Dez") & hpg["É Subtotal"].astype(bool)]
        chave_a = _ch(dfa)
    else:
        dfa = chave_a = None

    def termo(d, ch, a, nomes):
        """(orçado, realizado) da primeira natureza da lista que existir no ano."""
        g = next((x for x in (d[(ch == _chave_dre(nm)) & (d["ano"] == a)] for nm in nomes)
                  if not x.empty), None)
        if g is None:
            return None
        o, r = g["Orçado YTD"].map(lambda x: num(x) or 0.0), g["Realizado YTD"].map(lambda x: num(x) or 0.0)
        i = (o.abs() + r.abs()).idxmax()
        return float(o[i]), float(r[i])

    def valor(d, ch, a, rot, termos):
        """Soma com sinal dos termos no ano, ou None se algum termo falta na base."""
        vo = vr = 0.0
        for sinal, nomes in termos:
            t = termo(d, ch, a, nomes)
            if t is None:
                return None
            vo, vr = vo + sinal * t[0], vr + sinal * t[1]
        if cc == "HPG" and rot == "Receita Bruta" and a in RB_SEM_AVALIACAO_ANOS:
            do, dr = _desconto_avaliacao(d, ch, a)
            vo, vr = vo - do, vr - dr
        return vo, vr

    # plantel médio de cada ano, igual em todos os slides do grupo (ver plantel_medio):
    # Jan–mês, a janela das barras, e nos anos fechados a "média ano" (Jan–Dez) — o
    # rótulo era só "ano" e confundia (Arthur, 30/11/2026).
    pm = {}
    for a in anos:
        p = {"plantel": plantel_medio(a, m)}
        if a < ano and m < 12:
            p["plantel_ano"] = plantel_medio(a, 12)
        pm[a] = {k: v for k, v in p.items() if v is not None}

    out = []
    for rot, nomes in cfg["naturezas"]:
        vals = []
        for a in anos:
            v = valor(df, chave, a, rot, nomes)
            if v is None:
                vals.append({"ano": a, "orc": 0.0, "real": 0.0, **pm[a]})
                continue
            item = {"ano": a, "orc": v[0], "real": v[1], **pm[a]}
            va = valor(dfa, chave_a, a, rot, nomes) if dfa is not None and a < ano else None
            if va is not None:
                item["orc_ano"], item["real_ano"] = va
            vals.append(item)
        if not any(v["orc"] or v["real"] for v in vals):
            out.append(pend(n, titulo(rot), sub, "DRE_Historico.xlsx",
                            "sem acumulado dessa natureza na base"))
            continue
        out.append({"t": "dre_anos", "n": n, "titulo": titulo(rot), "sub": sub, "anos": vals,
                    "ytd": f"Jan–{ABR[m-1]}"})   # rótulo da legenda do acumulado
    return out


def so_trimestral(slide):
    """O contrário do so_mensal: slide que só entra na apresentação trimestral."""
    slide["so_trimestral"] = True
    return slide


def so_mensal(slides):
    """Marca os slides que recortam o MÊS — os que não vão no trimestral.

    Marcar em vez de montar um segundo deck: o trimestral é o mesmo conteúdo com
    um recorte a menos, e duplicar o build significaria manter duas versões da
    mesma regra."""
    for x in (slides if isinstance(slides, list) else [slides]):
        x["so_mensal"] = True
    return slides if isinstance(slides, list) else [slides]


def oculto(slide):
    """Slide que existe no arquivo mas não entra na apresentação — o 'ocultar
    slide' do PowerPoint, e o PPTX sai com ele marcado assim. Desde 28/09/2026
    só o slide de comentários sem texto no mês fica oculto; os acumulados e a
    contagem por local voltaram à apresentação."""
    slide["oculto"] = True
    return slide


def monta_deck(m, ano, ctx):
    importa_fotos_da_pasta(ctx["conteudo"], ano, m)
    cont = conteudo_do_mes(ctx["conteudo"], f"{ano}-{m:02d}")
    # um registro por mês montado; o do último (o deck padrão) é o que fica
    _registra_conteudo("conteúdo do hub (comite_conteudo)", f"{ano}-{m:02d}")
    safra = safra_do_deck(ano, m)
    # a estação sai na posição do último dia do mês do deck (ver `_prenhez`)
    corte = _mes_seguinte(date(ano, m, 1)) - timedelta(days=1)
    if (safra, corte) not in ctx["estacao_por_safra"]:
        ctx["estacao_por_safra"][(safra, corte)] = (slides_estacao(safra, corte), slide_coberturas(safra))
    est_slides, cob_slide = ctx["estacao_por_safra"][(safra, corte)]
    MES, yy = MESES[m - 1].upper(), str(ano)[2:]
    s = [
        {"t": "capa", "titulo": "RELATÓRIO DE DESEMPENHO ESTRATÉGICO",
         "mes": f"{MES} / {ano}", "org": "HARAS PAO GRANDE"},
        {"t": "agenda", "titulo": "AGENDA",
         "sub": f"RELATÓRIO DESEMPENHO ESTRATÉGICO — {MES}/{yy}",
         "itens": [{"n": "01", "titulo": "FINANCEIRO", "sub": "DRE Haras · Caixa · Plantel"},
                   {"n": "02", "titulo": "ESTAÇÃO DE MONTA", "sub": "Embriões · Doadoras · Garanhões"},
                   {"n": "03", "titulo": "EXPOSIÇÕES", "sub": "Programação e resultados"},
                   {"n": "04", "titulo": "VENDAS", "sub": "Pipeline e contratos"},
                   {"n": "05", "titulo": "DECISÕES E MANEJO", "sub": "Plantel · Obras · Casa"}]},
        slide_pendencias(cont, m, ano),
        divisor(1, "FINANCEIRO", f"DRE Haras  ·  Caixa  ·  Plantel  |  {MES} {ano}"),
    ]
    s = [x for x in s if x]
    # O relatório abrevia o mês no resumo do Haras ("JUL/26") e escreve por
    # extenso no Caixa e na Casa ("JULHO/26"). É o título que o haras conhece.
    mesano, mesano_ext = f"{ABR[m-1].upper()}/{yy}", f"{MES}/{yy}"

    # Mês gerado antes de a controladoria fechar: o financeiro fica pendente em
    # vez de mostrar o pouco que já foi lançado como se fosse o mês inteiro.
    # "Atualizar" depois do fechamento (e do extractor) preenche.
    fechado = m in ctx["meses_dre"]

    def dre(n, titulo, sub, linhas, layout):
        if not fechado:
            return pend(n, titulo, sub, "DRE_Historico.xlsx", "o DRE do mês ainda não fechou")
        if not linhas:
            return pend(n, titulo, sub, "DRE_Historico.xlsx", "sem linha para esse recorte no histórico")
        return {"t": "dre", "n": n, "titulo": titulo, "sub": sub, "layout": layout, "linhas": linhas}

    novo = (ano, m) >= RESUMO_NOVO_DESDE
    gab_resumo = GAB_RESUMO if novo else GAB_RESUMO_ATE_JUL26
    gab_caixa, gab_casa = (GAB_CAIXA_NOVO, GAB_CASA_NOVO) if novo else (GAB_CAIXA, GAB_CASA)
    face_comp = _na_ordem_oficial(dre_mes("HPG", "Competência", ano, m),
                                  gabarito(DRE_HARAS, "Real x Orçado (Comp)"))
    s += so_mensal(dre(4, f"RESUMO FINANCEIRO — HARAS COMPETÊNCIA — ORÇADO X REALIZADO {mesano}",
                       "",
                       linhas_face(face_comp, gab_resumo), "resumo"))
    for n, tema, titulo in ((5, "custos", "ANÁLISE DE CUSTOS"), (6, "despesas", "ANÁLISE DE DESPESAS")):
        pags = paginas_analise(ano, m, tema) if fechado else [None]
        for k, linhas in enumerate(pags, 1):
            parte = f"Parte {k} de {len(pags)}" if len(pags) > 1 else ""
            s += so_mensal(dre(n, f"{titulo} — {MES} {ano}",
                               parte, linhas, "analise"))
    # Ordem pedida pelo Arthur em 14/10/2026: os comentários do MÊS logo depois da
    # análise de despesas do mês, e só no mensal; estoque e movimentação do plantel
    # depois dos comentários de investimentos (YTD).
    s += so_mensal(slides_comentarios(cont, m, ano))
    face_ytd = _na_ordem_oficial(dre_ytd("HPG", "Competência", ano, m),
                                 gabarito(DRE_HARAS, "Real x Orçado (Comp)"))
    # O acumulado entra na apresentação, com os cartões do relatório em cima; os
    # números são os das colunas YTD da própria face, nas mesmas linhas do resumo
    # do mês. O relatório deixava o YTD oculto; o Arthur pediu os três slides
    # ocultos de volta à apresentação em 28/09. Sem subtítulo: o título já diz o
    # período.
    ytd = dre(7, f"HARAS COMPETÊNCIA — ACUMULADO JAN–{ABR[m-1].upper()} {ano} (YTD)", "",
              linhas_face(face_ytd, gab_resumo), "resumo")
    if ytd["t"] == "dre":
        ytd.update(kpis=kpis_ytd(ytd["linhas"]),
                   cab=["NATUREZA", "ORÇADO YTD", "REALIZADO YTD", "∆ R$ k", "∆ %"])
    s.append(ytd)
    # a análise do acumulado: a mesma regra da do mês (subgrupos fixos, aberturas
    # por variação de R$ 2 mil), sobre o YTD
    if (ano, m) >= ANALISE_DINAMICA_DESDE:
        for tema, titulo in (("custos", "ANÁLISE DE CUSTOS"), ("despesas", "ANÁLISE DE DESPESAS")):
            pags = paginas_analise(ano, m, tema, ytd=True) if fechado else [None]
            for k, linhas in enumerate(pags, 1):
                x = dre(7, f"{titulo} — ACUMULADO JAN–{ABR[m-1].upper()} {ano} (YTD)",
                        f"Parte {k} de {len(pags)}" if len(pags) > 1 else "", linhas, "analise")
                if x["t"] == "dre":
                    x["cab"] = ["NATUREZA", "ORÇADO YTD", "REALIZADO YTD", "∆ R$ k", "∆ %"]
                s.append(x)
    s += slides_grafico_dre(ano, m)
    # a aba Investimentos é do mesmo DRE anual e se preenche no mesmo fechamento
    s += (slides_investimentos(m, ano) if fechado else
          [pend(9, f"INVESTIMENTOS — COMENTÁRIOS {ano}", "", DRE_HARAS.name,
                "o DRE do mês ainda não fechou")])
    # estoque e movimentação do plantel, juntos, depois dos comentários de
    # investimentos (Arthur, 14/10/2026)
    s.append(slide_estoque(m, ano))
    s.append(slide_movimentacao(m, ano))
    face_cx = _na_ordem_oficial(dre_mes("HPG", "Caixa", ano, m), gabarito(DRE_HARAS, "Real x Orçado (Caixa)"))
    s += so_mensal(dre(10, f"HARAS CAIXA — ORÇADO X REALIZADO {mesano_ext}",
                       "",
                       linhas_face(face_cx, gab_caixa), "caixa"))
    # o acumulado do caixa, na geometria do slide do mês (pedido do Arthur, 14/10/2026)
    face_cx_ytd = _na_ordem_oficial(dre_ytd("HPG", "Caixa", ano, m),
                                    gabarito(DRE_HARAS, "Real x Orçado (Caixa)"))
    cx_ytd = dre(10, f"HARAS CAIXA — ORÇADO X REALIZADO ACUMULADO JAN–{ABR[m-1].upper()} {ano}", "",
                 linhas_face(face_cx_ytd, gab_caixa), "caixa")
    if cx_ytd["t"] == "dre":
        cx_ytd["cab"] = ["NATUREZA", "ORÇADO YTD", "REALIZADO YTD", "∆ R$ k", "∆ %"]
    s.append(cx_ytd)
    face_casa = _na_ordem_oficial(dre_mes("FPG", "Caixa", ano, m),
                                  gabarito(_registra("DRE anual (Casa)", DRE_CASA), "Real x Orçado"))
    s += so_mensal(dre(13, f"RESUMO FINANCEIRO — CASA/FPG — ORÇADO X REALIZADO {mesano_ext}",
                       "",
                       linhas_face(face_casa, gab_casa, CASA_EXTRAS, "Tributos"), "casa"))
    face_casa_ytd = _na_ordem_oficial(dre_ytd("FPG", "Caixa", ano, m), gabarito(DRE_CASA, "Real x Orçado"))
    s.append(dre(14, f"CASA/FPG — ORÇADO X REALIZADO ACUMULADO JAN–{ABR[m-1].upper()} {ano}",
                 "",
                 linhas_face(face_casa_ytd, gab_casa, CASA_EXTRAS, "Tributos"), "casa"))
    # os gráficos por ano da Casa, logo depois do acumulado dela (como os do Haras)
    s += slides_grafico_dre(ano, m, "FPG")

    s.append(divisor(2, "ESTAÇÃO DE MONTA", f"Embriões  ·  Doadoras  ·  Garanhões  |  {safra}"))
    s += est_slides
    s.append(cob_slide)

    s.append(divisor(3, "EXPOSIÇÕES", f"Programação  ·  Resultados  |  {MES} {ano}"))
    s += slides_exposicoes(cont, ano, ctx["conteudo"], m, ctx.get("sgpg"))

    s.append(divisor(4, "VENDAS", f"Pipeline Comercial  ·  Contratos {ano}  |  {MES} {ano}"))
    s += slides_vendas(m, ano)
    s.append(slide_inadimplencia(m, ano))
    for x in slides_embrioes(m, ano):
        s += divide_contratos(x)

    s.append(divisor(5, "DECISÕES E MANEJO", f"Plantel  ·  Obras  ·  Casa  |  {MES} {ano}"))
    # a contagem por local não está no relatório dela; entra na apresentação
    # desde 28/09 (antes ficava oculta)
    s.append(slide_contagem(m, ano))
    s += slides_manejo(ctx["conteudo"], m, ano)
    s += slides_fotos(cont, m, ano)
    s.append({"t": "encerramento", "titulo": "HARAS PAO GRANDE",
              "sub": f"Relatório de Desempenho Estratégico  ·  {MES} {ano}"})
    return s


# comite.html é estático e carrega deck.js/deck.css/spec.js. Sem versão na URL, o
# navegador serve o cache e a mudança não aparece — o arquivo no disco está certo e a
# tela continua velha. O carimbo abaixo invalida o cache a cada build.
RE_ASSET = re.compile(r'((?:href|src)="assets/comite/(?:deck\.js|deck\.css|spec\.js|layout\.js))(?:\?v=\d+)?"')


def _versiona_assets():
    alvo = REPO / "comite.html"
    if not alvo.exists():
        return
    html = alvo.read_text(encoding="utf-8")
    v = datetime.now().strftime("%Y%m%d%H%M")
    novo = RE_ASSET.sub(lambda m: f'{m.group(1)}?v={v}"', html)
    if novo != html:
        alvo.write_text(novo, encoding="utf-8")
        print(f"  [cache] assets do deck versionados: v={v}")


def build(so_mes=None, base=None):
    """Monta o deck. `base` é o comite.json publicado: com ela, só `so_mes` se
    remonta e os outros meses seguem exatamente como estão no ar."""
    ano = so_mes.year if so_mes else 2026
    ctx = {}
    if _dre_hist() is None:
        aviso(f"DRE_Historico.xlsx não encontrado em {DRE_DIR} — seção financeira fica "
              "pendente. É saída do LxDREdataExtractor.py, que grava na pasta dele mesmo")
        meses = []
    else:
        meses = meses_fechados(ano=ano)
        if meses:
            print(f"  [dre] meses fechados em {ano}: "
                  f"{', '.join(ABR[x-1] for x in meses)}")
    ctx["meses_dre"] = set(meses)
    if not meses:
        meses = [so_mes.month] if so_mes else [date.today().month]
        aviso("nenhum mês com realizado no DRE — deck sai só com as bases não-financeiras")

    # a estação é da safra do MÊS DO DECK, e um build pode montar meses de safras
    # diferentes (julho é 25/26, agosto é 26/27), cortada no fim do mês — resolve
    # por (safra, corte), uma vez cada
    ctx["estacao_por_safra"] = {}
    ctx["conteudo"] = le_conteudo()
    ctx["sgpg"] = le_sgpg()

    alvo = [so_mes.month] if so_mes else meses
    decks = {}
    for m in alvo:
        decks[f"{ano}-{m:02d}"] = monta_deck(m, ano, ctx)
    if base:
        decks = {**base.get("decks", {}), **decks}

    chaves = sorted(decks)
    # As fontes que os resolvedores compartilhados registram (roster, receptoras,
    # controle mensal) ficam em PGSemanalReport._FONTES_USADAS; as deste módulo, em
    # _FONTES. A auditoria quer as duas na mesma lista.
    fontes = {}
    for rotulo, caminho in list(_FONTES_COMPARTILHADAS.items()) + list(_FONTES.items()):
        p = Path(caminho)
        try:
            quando = datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="minutes")
        except OSError:
            quando = None
        fontes[rotulo] = {"arquivo": p.name, "caminho": caminho_curto(p),
                          "pasta": p.parent.name, "modificado": quando}
    fontes.update(_FONTES_REMOTAS)
    # comentário × DRE, por mês, para a auditoria; o mês remontado substitui o
    # publicado, e o que ficou sem comentário sai
    conferencias = {k: v for k, v in {**(base or {}).get("conferencias", {}),
                                      **_CONFERENCIAS}.items() if v}

    payload = {"meses": chaves, "padrao": chaves[-1], "avisos": avisos,
               "labels": {k: f"{MESES[int(k[5:]) - 1]} {k[:4]}" for k in chaves},
               "fontes": fontes, "conferencias": conferencias, "decks": decks}
    OUT.mkdir(parents=True, exist_ok=True)
    js = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=_json_default)
    (OUT / "spec.json").write_text(js, encoding="utf-8")
    (OUT / "spec.js").write_text(f"window.COMITE_SPEC = {js};\n", encoding="utf-8")
    _versiona_assets()
    n = len(decks[chaves[-1]])
    p = sum(1 for x in decks[chaves[-1]] if x["t"] == "pendente")
    print(f"[comite] {len(chaves)} meses ({chaves[0]} … {chaves[-1]}) · {n} slides "
          f"({n - p} com conteúdo, {p} pendentes) · {len(js)//1024} KB -> assets/comite/spec.js")


def _deck_publicado() -> dict:
    """O comite.json que está no bucket — de onde saem os meses que não se remontam
    e qual é o mês no ar."""
    url, key = _supabase_env()
    if not url:
        sys.exit("sem SUPABASE_URL/SERVICE_ROLE no .env — não dá pra ler o deck publicado")
    r = requests.get(f"{url}/storage/v1/object/hpg-data/comite.json",
                     headers={"Authorization": f"Bearer {key}"}, timeout=180)
    r.raise_for_status()
    return r.json()


def _chave_mes(k: str) -> date:
    return date(int(k[:4]), int(k[5:7]), 1)


def _atualiza_base_bi(mes: date):
    """O estoque do mês sai do base_bi, que sai do controle mensal do Drive. Era passo
    manual ("rode PGDataExtractor.py + PGBaseBI.py"); com o botão do hub — na Azure, sem
    ninguém para rodar — o mês pedido é extraído aqui e a base, reconsolidada. Mês sem
    controle no Drive ainda: segue, e o slide do estoque sai pendente como antes."""
    import PGBaseBI
    import PGDataExtractor
    from _pg_common import parse_mes_aaaa
    try:
        PGDataExtractor.extract_mes(parse_mes_aaaa(f"{mes.month:02d}/{mes.year}"))
        PGBaseBI.write_outputs(PGBaseBI.build_base())
        print(f"  [estoque] base_bi com {MESES[mes.month - 1].lower()}/{mes.year} reconsolidado")
    except Exception as exc:
        print(f"  [estoque] {MESES[mes.month - 1].lower()}/{mes.year} fora do base_bi: {exc!r}")


if __name__ == "__main__":
    # Os dois pedidos do botão do hub (tools/agente_hub.py). Nenhum remonta os
    # meses anteriores — até 30/09/2026 cada clique refazia jan–ago inteiros, e
    # mês fechado não se regera.
    #   --atualizar  remonta o mês no ar (o `padrao` do deck publicado)
    #   --novo       gera o mês seguinte a ele, que vira o padrão
    if "--atualizar" in sys.argv or "--novo" in sys.argv:
        pub = _deck_publicado()
        mes = _chave_mes(pub["padrao"])
        if "--novo" in sys.argv:
            mes = _mes_seguinte(mes)
            libera = _mes_seguinte(mes)
            if date.today() < libera:
                print(f"ABORTADO: {MESES[mes.month - 1].lower()}/{mes.year} ainda não acabou — "
                      f"só pode ser gerado a partir de {libera:%d/%m/%Y}.")
                sys.exit(0)
        print(f"  [deck] {'gerando' if '--novo' in sys.argv else 'atualizando'} "
              f"{MESES[mes.month - 1].lower()}/{mes.year}; os outros "
              f"{len(pub.get('decks', {})) - ('--novo' not in sys.argv)} mês(es) ficam como publicados")
        _atualiza_base_bi(mes)
        build(mes, base=pub)
    elif len(sys.argv) > 1:
        try:
            mm, aaaa = sys.argv[1].split("/")
            build(date(int(aaaa), int(mm), 1))
        except ValueError:
            sys.exit(f"mês inválido: {sys.argv[1]!r} — use MM/AAAA (ex.: 06/2026)")
    else:
        build()
