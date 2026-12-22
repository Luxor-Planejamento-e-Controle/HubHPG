"""Planilha do grupo "EMBRIÕES E MATRIZES", mantida pelo hub.

Até dez/2026 o haras atualizava a planilha à mão, olhando a estação de monta
(estação atual, lavados positivos), e exportava os PDFs que vão pro grupo. Agora a
planilha vive no hub e o botão "Atualizar dados" faz essa conferência.

POR QUE A PLANILHA É GUARDADA, E NÃO RECALCULADA DO ZERO
-------------------------------------------------------
Ela tem informação que não existe em fonte nenhuma: LOCAL de cada linha, a grafia do
comprador, o embrião da safra anterior que ainda não nasceu (a estação não lança a
parição de quem nasceu fora dela), a aba de sócios/vendidos desde 2024/2025. Refazer
do zero trocaria isso tudo. Então a planilha do hub NASCE como cópia fiel da do haras
(mesma formatação, mesmo conteúdo) e cada clique só aplica o que a estação mudou.
O arquivo fica no bucket (`embrioes.xlsx`); o clique baixa, muda e devolve.

O QUE O BOTÃO MUDA (regras do haras, em 22/12/2026)
---------------------------------------------------
Entra: linha da aba ESTAÇÃO da safra atual com LAVADO "+", que ainda não está em
nenhuma das duas abas de embriões. Cota PG > 0 vai pra A NASCER, cota 0 vai pra
SÓCIOS-VENDIDOS. Embrião já perdido (algum "-" nos diagnósticos), abortado, com
óbito da receptora ou já nascido não entra.
Sai de A NASCER: o embrião que a estação marca como perdido, abortado, com óbito da
receptora ou parido, e o potro que já está no roster do plantel (nascimento com a
mesma doadora e receptora). A aba de sócios/vendidos é histórico: nada sai dela.
Muda em A NASCER: a cota, quando a da estação ficou diferente (venda de parte do
embrião). Vai junto o comprador da estação. Cota zerada passa pra SÓCIOS-VENDIDOS.
O resto da linha (data, local, grafia) não é tocado.

PRENHEZES vem da aba MATRIZES da estação: entra a matriz da safra atual com 15D "+",
sai a que abortou ou pariu.

Uso:
    python tools/build_embrioes.py            # baixa a do bucket, atualiza, gera os PDFs
    python tools/build_embrioes.py --semear   # recomeça da planilha do haras, sem mudar nada
    python tools/build_embrioes.py --local    # usa _cache/embrioes/embrioes.xlsx, sem bucket
    python tools/build_embrioes.py --ensaio   # mostra o que mudaria, não grava nada
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import unicodedata
from copy import copy
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tools"))

from PGSemanalReport import (  # noqa: E402
    _latest_emb_matrizes, _latest_estacao_master, _latest_no_plantel,
    _nascimentos_do_roster, _receptoras_cru, _safra_da_data, _safra_valida,
    safra_vigente,
)

SAIDA = ROOT / "_cache" / "embrioes"
PLANILHA = SAIDA / "embrioes.xlsx"
SPEC = ROOT / "assets" / "embrioes" / "spec.json"
OBJ_PLANILHA = "embrioes.xlsx"   # no bucket hpg-data; prefixo = hub_can('embrioes')

HDR = 3          # linha do cabeçalho nas abas da planilha
LINHA1 = 4       # primeira linha de dado
COL1 = 2         # coluna B: a A é margem

ABA_PG = "EMBRIÕES PAO GRANDE"
ABA_SOC = "EMBRIOES SOCIOS - VENDIDOS"
ABA_PRE = "PRENHEZES"

# (aba, chave, título do PDF, nome do arquivo, larguras em mm). As colunas do PDF são
# as da aba, na ordem da aba. Larguras somam os 277 mm úteis do A4 paisagem.
PAGINAS = [
    (ABA_PG, "pg", "EMBRIÕES PG {data}.pdf", [38, 40, 17, 18, 20, 27, 18, 16, 83]),
    (ABA_SOC, "socios", "EMBRIÕES SÓCIOS-VENDIDOS {data}.pdf", [42, 42, 20, 26, 22, 28, 22, 75]),
    (ABA_PRE, "prenhezes", "PRENHEZES {data}.pdf", [50, 50, 25, 30, 35, 87]),
]

# LOCAL das linhas novas = onde a receptora está na planilha de receptoras, no
# vocabulário da planilha do grupo. Nas 17 linhas da 26/27, 13 batiam assim — todas
# as lançadas desde outubro; as outras 4 o haras pôs PAO GRANDE onde a receptora está
# no arrendamento.
LOCAL_DA_RECEPTORA = {
    "ARRENDAMENTO CESAR FURTADO": "ARRENDAMENTO",
    "PAO GRANDE": "PAO GRANDE",
    "SOCIO": "SOCIO",
    "VENDIDA": "COMPRADOR",
    "SOCIO - VENDIDA": "COMPRADOR",
}


# ------------------------------------------------------------------ texto e chaves
def _sa(s) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(s))
                   if unicodedata.category(c) != "Mn")


def N(v) -> str:
    """Comparável: sem acento, maiúsculo, espaço simples."""
    return " ".join(_sa(v).upper().split()) if v is not None else ""


def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _receptora(v) -> str:
    """Identidade da receptora entre as planilhas: '080', '.080', 80.0 e '080 CF' são
    a mesma; '461 PG (479)' é a 461; 'CRIOULA BAIA ESCURA (831)' é a 831."""
    s = N(_txt(v)).lstrip(".")
    m = re.match(r"^0*(\d+)", s)
    if m:
        return m[1]
    m = re.search(r"\((\d+)\)", s)
    return m[1] if m else s


def _w1(v) -> str:
    """Primeira palavra: o haras escreve 'CAMORRA DO BACURI' e 'CAMORRA BACURI',
    'FAVACHO DE ALCATEIA' e 'FAVACHO ALCATÉIA'."""
    p = N(v).split(" ")
    return p[0] if p else ""


def _chave(doadora, garanhao, receptora) -> tuple:
    return (_receptora(receptora), _w1(doadora), _w1(garanhao))


def _data(v):
    if isinstance(v, datetime):
        return v.date() if v.year > 1900 else None
    if isinstance(v, date):
        return v
    return None


def _sem_marca(comprador) -> str:
    """'50% LUIZ FELIPE/socio' -> '50% LUIZ FELIPE'. A marca é da estação, a planilha
    do grupo não a escreve."""
    return re.sub(r"\s*/\s*(vendid[oa]|socio|sócio)\s*$", "", _txt(comprador),
                  flags=re.I).strip()


def _status_comprador(comprador) -> str:
    return "SOCIO" if re.search(r"/\s*s[oó]cio\s*$", _txt(comprador), re.I) else "VENDIDO"


# ------------------------------------------------------------------ fontes
def _hdr_idx(linha, *nomes) -> int | None:
    alvo = {N(n) for n in nomes}
    for i, h in enumerate(linha):
        if h is not None and N(h) in alvo:
            return i
    return None


def _ler_estacao(src: Path) -> tuple[list[dict], list[dict]]:
    """Linhas das abas ESTAÇÃO e MATRIZES, colunas pelo cabeçalho."""
    wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
    embr, matr = [], []
    for aba, destino in (("ESTAÇÃO", embr), ("MATRIZES", matr)):
        if aba not in wb.sheetnames:
            continue
        linhas = list(wb[aba].iter_rows(values_only=True))
        hi = next((i for i, r in enumerate(linhas[:8])
                   if _hdr_idx(r, "GARANHÃO") is not None), None)
        if hi is None:
            continue
        h = linhas[hi]
        c = {
            "doadora": _hdr_idx(h, "DOADORA", "MATRIZ"),
            "garanhao": _hdr_idx(h, "GARANHÃO"),
            "cota": _hdr_idx(h, "COTAS \nEMBRIÃO", "COTAS EMBRIÃO"),
            "socio": _hdr_idx(h, "SÓCIO \nEMBRIÃO", "SÓCIO EMBRIAO", "SÓCIO EMBRIÃO"),
            "ia": _hdr_idx(h, "IA/ COBRIÇÃO\n(DATA)", "IA/ COBRIÇÃO (DATA)"),
            "ovulacao": _hdr_idx(h, "OVULAÇÃO\n(DATA)", "OVULAÇÃO (DATA)"),
            "lavado": _hdr_idx(h, "LAVADO"),
            "receptora": _hdr_idx(h, "RECEPTORA"),
            "d15": _hdr_idx(h, "15D"), "d30": _hdr_idx(h, "30D"),
            "d45": _hdr_idx(h, "45D"), "d60": _hdr_idx(h, "60D"),
            "aborto": _hdr_idx(h, "ABORTO"),
            "aborto_data": _hdr_idx(h, "ABORTO (DATA)"),
            "obito_rec": _hdr_idx(h, "ÓBITO RECEPTORA (DATA)"),
            "paricao": _hdr_idx(h, "PARIÇÃO\n(DATA)", "PARIÇÃO (DATA)"),
            "local": _hdr_idx(h, "LOCAL MATRIZ"),
            "status": _hdr_idx(h, "STATUS"),
            "comprador": _hdr_idx(h, "COMPRADOR"),
            "estacao": _hdr_idx(h, "ESTAÇÃO"),
        }
        for n, r in enumerate(linhas[hi + 1:], start=hi + 2):
            g = lambda k: (r[c[k]] if c[k] is not None and c[k] < len(r) else None)
            if g("doadora") is None:
                continue
            ia, ov = _data(g("ia")), _data(g("ovulacao"))
            safra = _txt(g("estacao"))
            if not _safra_valida(safra) and (ia or ov):
                # ESTAÇÃO arrastada ('2026/2028') ou vazia: vale a da data
                safra = _safra_da_data(ia or ov)
            diag = [N(g(k)) for k in ("d15", "d30", "d45", "d60")]
            cota, socio = g("cota"), g("socio")
            try:
                cota_pg = float(cota) if cota not in (None, "") else (
                    1 - float(socio) if socio not in (None, "") else 1.0)
            except (TypeError, ValueError):
                cota_pg = 1.0
            destino.append({
                "linha": n, "aba": aba,
                "doadora": _txt(g("doadora")), "garanhao": _txt(g("garanhao")),
                "receptora": g("receptora"),
                "ia": ia, "ovulacao": ov, "safra": safra,
                "lavado": N(g("lavado")), "diag": diag,
                "perda": any(d not in ("+", "") for d in diag),
                "aborto": N(g("aborto")) == "SIM" or _data(g("aborto_data")) is not None,
                "obito": g("obito_rec") is not None,
                "paricao": _data(g("paricao")),
                "cota_pg": round(max(0.0, min(1.0, cota_pg)), 4),
                "comprador": _txt(g("comprador")),
                "status": _txt(g("status")),
                "local": _txt(g("local")),
            })
    wb.close()
    return embr, matr


def _locais_receptoras() -> tuple[dict, str]:
    src = _latest_no_plantel("*PLANTEL ARRENDAMENTOS E RECEPTORAS.xlsx", "receptoras")
    out = {}
    for nome, info in _receptoras_cru(src).items():
        k = _receptora(re.sub(r" \(\d+\)$", "", nome))   # tira o ' (2)' de nome repetido
        # mais de uma linha com o mesmo número: a PRENHA manda
        if k not in out or (info.get("status") or "").upper().startswith("PRENHA"):
            out[k] = info
    return out, src.name


# ------------------------------------------------------------------ planilha
def _cabecalho(ws) -> dict:
    """{NOME NORMALIZADO: coluna (1-based)} da linha 3."""
    out = {}
    for c in range(COL1, ws.max_column + 1):
        v = ws.cell(HDR, c).value
        if v is not None and N(v):
            out.setdefault(N(v), c)
    return out


def _ultima_col(ws) -> int:
    hdr = _cabecalho(ws)
    return max(hdr.values()) if hdr else COL1


def _linhas(ws) -> list[list]:
    """Linhas de dado como lista de valores, da coluna B até a última com cabeçalho
    (+1: a aba de embriões tem uma coluna K sem título onde o haras marca 'OK')."""
    fim = _ultima_col(ws) + 1
    out = []
    for r in range(LINHA1, ws.max_row + 1):
        vals = [ws.cell(r, c).value for c in range(COL1, fim + 1)]
        if vals[0] is None or not str(vals[0]).strip():
            continue
        out.append(vals)
    return out


def _grava(ws, linhas: list[list]):
    """Reescreve a área de dados. Estilo de cada coluna = o da primeira linha de dado
    do arquivo; abaixo da última linha a célula volta a ser margem (sem borda)."""
    fim = _ultima_col(ws) + 1
    ncols = fim - COL1 + 1
    modelo = [copy(ws.cell(LINHA1, c)._style) for c in range(COL1, fim + 1)]
    vazio = copy(ws.cell(LINHA1, 1)._style)
    altura = ws.row_dimensions[LINHA1].height
    hdr = _cabecalho(ws)
    c_data, c_prev = hdr.get("DATA"), hdr.get("PREV PARTO")
    ultima = max(ws.max_row, LINHA1 + len(linhas))
    for i in range(ultima - LINHA1 + 1):
        r = LINHA1 + i
        vals = linhas[i] if i < len(linhas) else None
        for j in range(ncols):
            cel = ws.cell(r, COL1 + j)
            if vals is None:
                cel.value = None
                cel._style = copy(vazio)
                continue
            v = vals[j] if j < len(vals) else None
            # PREV PARTO é fórmula da própria linha: depois de tirar uma linha de cima,
            # '=D7+330' tem de virar '=D6+330'
            if c_prev and COL1 + j == c_prev and c_data and (
                    v is None or (isinstance(v, str) and v.startswith("="))):
                v = f"={openpyxl.utils.get_column_letter(c_data)}{r}+330"
            cel.value = v
            cel._style = copy(modelo[j])
        if vals is not None and altura:
            ws.row_dimensions[r].height = altura
    if ws.auto_filter.ref:
        ws.auto_filter.ref = (f"B{HDR}:{openpyxl.utils.get_column_letter(fim - 1)}"
                              f"{LINHA1 + max(len(linhas), 1) - 1}")


# ------------------------------------------------------------------ regras
def _acha(linha_chave: tuple, quando, estacao: list[dict]):
    """Linha da ESTAÇÃO do embrião: mesma receptora, doadora e garanhão; entre
    homônimas (a receptora volta a ser usada na safra seguinte), a de data mais perto."""
    cands = [e for e in estacao
             if _chave(e["doadora"], e["garanhao"], e["receptora"]) == linha_chave]
    if len(cands) <= 1 or not quando:
        return cands[0] if cands else None
    return min(cands, key=lambda e: abs(((e["ovulacao"] or e["ia"] or quando) - quando).days))


def _fora(e: dict) -> str | None:
    if e["perda"]:
        return "perdido na estação (" + "/".join(d or "·" for d in e["diag"]) + ")"
    if e["aborto"]:
        return "aborto na estação"
    if e["obito"]:
        return "óbito da receptora na estação"
    if e["paricao"]:
        return f"parição em {e['paricao']:%d/%m/%Y} na estação"
    return None


def _casa_nascimento(n: dict, doadora, garanhao, receptora, desde) -> bool:
    """O potro do roster é deste embrião? Mesma doadora e garanhão, nascido entre 280 e
    400 dias depois da data da linha, e mesma receptora quando o roster a diz. Potro
    que já ganhou nome ('QUANTICO DA PAO GRANDE') vem sem receptora no nome."""
    if (_w1(n.get("mae")), _w1(n.get("pai"))) != (_w1(doadora), _w1(garanhao)):
        return False
    if n.get("receptora") and _receptora(n["receptora"]) != _receptora(receptora):
        return False
    d = date.fromisoformat(n["data"])
    if desde is None:
        return bool(n.get("receptora"))
    return desde + timedelta(days=280) <= d <= desde + timedelta(days=400)


def _nascido(doadora, garanhao, receptora, desde, nasc: list[dict],
             todas: list[tuple]) -> dict | None:
    """Nascimento do roster que é desta linha. Sem receptora no roster e com mais de
    uma linha que serviria (duas LOUCURA x FIGO da mesma safra), não decide: a linha
    fica, porque tirar a errada é pior que esperar o haras lançar a parição."""
    for n in nasc:
        if not _casa_nascimento(n, doadora, garanhao, receptora, desde):
            continue
        if not n.get("receptora") and sum(
                1 for t in todas if _casa_nascimento(n, *t)) > 1:
            continue
        return n
    return None


def _rotulo(doadora, garanhao, receptora) -> str:
    return f"{_txt(doadora)} x {_txt(garanhao)} (RECEP {_txt(receptora)})"


def atualizar(wb, estacao: list[dict], matrizes: list[dict], locais: dict,
              nasc: list[dict], safra: str) -> list[dict]:
    mud = []
    ws_pg, ws_soc = wb[ABA_PG], wb[ABA_SOC]
    hp, hs = _cabecalho(ws_pg), _cabecalho(ws_soc)
    ip = {k: v - COL1 for k, v in hp.items()}
    is_ = {k: v - COL1 for k, v in hs.items()}
    pg, soc = _linhas(ws_pg), _linhas(ws_soc)

    def col(linha, idx, nome):
        i = idx.get(nome)
        return linha[i] if i is not None and i < len(linha) else None

    def poe(linha, idx, nome, valor):
        i = idx.get(nome)
        if i is None:
            return
        while len(linha) <= i:
            linha.append(None)
        linha[i] = valor

    def nova(idx, largura, campos: dict) -> list:
        linha = [None] * largura
        for nome, v in campos.items():
            poe(linha, idx, nome, v)
        return linha

    def local_de(receptora) -> str | None:
        info = locais.get(_receptora(receptora))
        if not info:
            return None
        return LOCAL_DA_RECEPTORA.get(N(info.get("local")), _txt(info.get("local")) or None)

    def receptora_cel(v):
        return int(v) if isinstance(v, float) and v.is_integer() else v

    # 1) A NASCER: saídas e mudanças de cota
    todas = [(col(l, ip, "DOADORA"), col(l, ip, "GARANHAO"), col(l, ip, "RECEPTORA"),
              _data(col(l, ip, "DATA"))) for l in pg]
    fica = []
    for linha in pg:
        d, g, r = col(linha, ip, "DOADORA"), col(linha, ip, "GARANHAO"), col(linha, ip, "RECEPTORA")
        quando = _data(col(linha, ip, "DATA"))
        e = _acha(_chave(d, g, r), quando, estacao)
        rot = _rotulo(d, g, r)
        motivo = _fora(e) if e else None
        if not motivo:
            n = _nascido(d, g, r, quando, nasc, todas)
            if n:
                motivo = f"nasceu em {date.fromisoformat(n['data']):%d/%m/%Y} (roster do plantel)"
        if motivo:
            mud.append({"tipo": "saiu", "aba": ABA_PG, "animal": rot, "detalhe": motivo})
            continue
        if e:
            try:
                cota_atual = float(col(linha, ip, "COTA PG"))
            except (TypeError, ValueError):
                cota_atual = None
            if cota_atual is None or abs(cota_atual - e["cota_pg"]) > 0.001:
                comprador = _sem_marca(e["comprador"]) or None
                antes = (f"{cota_atual:.0%}" if cota_atual is not None else "vazia")
                if e["cota_pg"] <= 0.001:
                    soc.append(nova(is_, len(soc[0]) if soc else 9, {
                        "DOADORA": d, "GARANHAO": g, "DATA": col(linha, ip, "DATA"),
                        "RECEPTORA": r, "STATUS": _status_comprador(e["comprador"]),
                        "LOCAL": col(linha, ip, "LOCAL"),
                        "ESTACAO": col(linha, ip, "ESTACAO"), "COMPRADOR/SOCIO": comprador}))
                    mud.append({"tipo": "mudou", "aba": ABA_PG, "animal": rot,
                                "detalhe": f"cota PG {antes} → 0%: passou para sócios/vendidos"
                                           + (f" ({comprador})" if comprador else "")})
                    continue
                poe(linha, ip, "COTA PG", e["cota_pg"])
                poe(linha, ip, "COMPRADOR/SOCIO", comprador)
                mud.append({"tipo": "mudou", "aba": ABA_PG, "animal": rot,
                            "detalhe": f"cota PG {antes} → {e['cota_pg']:.0%}"
                                       + (f" ({comprador})" if comprador else "")})
        fica.append(linha)
    pg = fica

    # 2) entradas da safra atual
    presentes = {_chave(col(l, ip, "DOADORA"), col(l, ip, "GARANHAO"), col(l, ip, "RECEPTORA"))
                 for l in pg}
    presentes |= {_chave(col(l, is_, "DOADORA"), col(l, is_, "GARANHAO"),
                         col(l, is_, "RECEPTORA")) for l in soc}
    for e in estacao:
        if e["safra"] != safra or e["lavado"] != "+" or _fora(e):
            continue
        k = _chave(e["doadora"], e["garanhao"], e["receptora"])
        if k in presentes:
            continue
        quando = e["ovulacao"] or e["ia"]
        if _nascido(e["doadora"], e["garanhao"], e["receptora"], quando, nasc,
                    [(e["doadora"], e["garanhao"], e["receptora"], quando)]):
            continue
        presentes.add(k)
        dt = datetime.combine(quando, datetime.min.time()) if quando else None
        rec = receptora_cel(e["receptora"])
        comprador = _sem_marca(e["comprador"]) or None
        rot = _rotulo(e["doadora"], e["garanhao"], rec)
        if e["cota_pg"] > 0.001:
            pg.append(nova(ip, len(pg[0]) if pg else 10, {
                "DOADORA": e["doadora"], "GARANHAO": e["garanhao"], "DATA": dt,
                "PREV PARTO": None, "RECEPTORA": rec, "LOCAL": local_de(rec),
                "ESTACAO": e["safra"], "COTA PG": e["cota_pg"], "COMPRADOR/SOCIO": comprador}))
            mud.append({"tipo": "entrou", "aba": ABA_PG, "animal": rot,
                        "detalhe": f"lavado + em {quando:%d/%m/%Y}, cota PG {e['cota_pg']:.0%}"
                        if quando else f"cota PG {e['cota_pg']:.0%}"})
        else:
            soc.append(nova(is_, len(soc[0]) if soc else 9, {
                "DOADORA": e["doadora"], "GARANHAO": e["garanhao"], "DATA": dt,
                "RECEPTORA": rec, "STATUS": _status_comprador(e["comprador"]),
                "LOCAL": local_de(rec), "ESTACAO": e["safra"], "COMPRADOR/SOCIO": comprador}))
            mud.append({"tipo": "entrou", "aba": ABA_SOC, "animal": rot,
                        "detalhe": f"{_status_comprador(e['comprador']).lower()}"
                                   + (f" — {comprador}" if comprador else "")})

    _grava(ws_pg, pg)
    _grava(ws_soc, soc)

    # 3) PRENHEZES (aba MATRIZES da estação)
    if ABA_PRE in wb.sheetnames:
        ws = wb[ABA_PRE]
        ix = {k: v - COL1 for k, v in _cabecalho(ws).items()}
        pre = _linhas(ws)

        def acha_m(m, g, quando):
            cs = [x for x in matrizes if _w1(x["doadora"]) == _w1(m) and _w1(x["garanhao"]) == _w1(g)]
            if quando:
                cs = [x for x in cs if x["ia"] and abs((x["ia"] - quando).days) <= 30]
            return cs[0] if cs else None

        fica = []
        for linha in pre:
            m, g = col(linha, ix, "MATRIZ"), col(linha, ix, "GARANHAO")
            x = acha_m(m, g, _data(col(linha, ix, "DATA")))
            motivo = None
            if x:
                if x["perda"]:
                    motivo = "perdida na estação"
                elif x["aborto"]:
                    motivo = "aborto na estação"
                elif x["paricao"]:
                    motivo = f"parição em {x['paricao']:%d/%m/%Y} na estação"
            if motivo:
                mud.append({"tipo": "saiu", "aba": ABA_PRE, "animal": f"{_txt(m)} x {_txt(g)}",
                            "detalhe": motivo})
                continue
            fica.append(linha)
        pre = fica
        for x in matrizes:
            if x["safra"] != safra or (x["diag"][0] if x["diag"] else "") != "+":
                continue
            if x["perda"] or x["aborto"] or x["paricao"]:
                continue
            if any(_w1(col(l, ix, "MATRIZ")) == _w1(x["doadora"])
                   and _w1(col(l, ix, "GARANHAO")) == _w1(x["garanhao"]) for l in pre):
                continue
            dt = datetime.combine(x["ia"], datetime.min.time()) if x["ia"] else None
            comprador = _sem_marca(x["comprador"]) or None
            pre.append(nova(ix, len(pre[0]) if pre else 7, {
                "MATRIZ": x["doadora"], "GARANHAO": x["garanhao"], "DATA": dt,
                "STATUS": x["status"] or None,
                "LOCAL": "PAO GRANDE" if N(x["local"]) == "PG" else (x["local"] or None),
                "COMPRADOR/SOCIO": comprador}))
            mud.append({"tipo": "entrou", "aba": ABA_PRE,
                        "animal": f"{x['doadora']} x {x['garanhao']}",
                        "detalhe": f"15D + (IA {x['ia']:%d/%m/%Y})" if x["ia"] else "15D +"})
        _grava(ws, pre)
    return mud


# ------------------------------------------------------------------ saídas
def _fmt(v, nome: str) -> str:
    if v is None or (isinstance(v, str) and not v.strip()):
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%d/%m/%Y")
    if nome == "COTA PG":
        try:
            p = float(v) * 100
        except (TypeError, ValueError):
            return _txt(v)
        return f"{p:.0f}%" if abs(p - round(p)) < 1e-6 else f"{p:.2f}%".replace(".", ",")
    return _txt(v)


def _tabela(ws) -> dict:
    """O que o hub e o PDF mostram: título, colunas com cabeçalho e as linhas já
    formatadas como na planilha (data DD/MM/AAAA, cota em %, PREV PARTO calculada)."""
    hdr = _cabecalho(ws)
    cols = sorted(hdr.values())
    nomes = [_txt(ws.cell(HDR, c).value) for c in cols]
    c_data, c_prev = hdr.get("DATA"), hdr.get("PREV PARTO")
    linhas = []
    for r in range(LINHA1, ws.max_row + 1):
        if ws.cell(r, COL1).value is None or not str(ws.cell(r, COL1).value).strip():
            continue
        out = []
        for c in cols:
            v = ws.cell(r, c).value
            if c == c_prev and isinstance(v, str) and v.startswith("="):
                d = _data(ws.cell(r, c_data).value) if c_data else None
                v = (d + timedelta(days=330)) if d else None
            out.append(_fmt(v, N(ws.cell(HDR, c).value)))
        linhas.append(out)
    return {"aba": ws.title, "titulo": _txt(ws.cell(HDR - 1, COL1).value) or ws.title,
            "colunas": nomes, "linhas": linhas}


def _pdfs(wb, quando: date) -> list[dict]:
    from build_pdf_embrioes import _pdf
    feitos = []
    for aba, chave, arquivo, larguras in PAGINAS:
        if aba not in wb.sheetnames:
            continue
        t = _tabela(wb[aba])
        if len(larguras) != len(t["colunas"]):
            larguras = None
        nome = arquivo.format(data=quando.strftime("%d-%m-%Y"))
        alvo = SAIDA / f"embrioes.{chave}.pdf"
        _pdf(alvo, t["titulo"], t["colunas"], t["linhas"], larguras)
        feitos.append({"aba": aba, "arquivo": nome, "obj": alvo.name, "linhas": len(t["linhas"])})
    return feitos


def _baixa_do_bucket() -> bool:
    import publish_hub
    url, key = publish_hub.env()
    return publish_hub.baixa(url, key, OBJ_PLANILHA, PLANILHA)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = sys.argv[1:]
    semear, local, ensaio = "--semear" in args, "--local" in args, "--ensaio" in args
    SAIDA.mkdir(parents=True, exist_ok=True)

    origem = None
    if not semear:
        if local and PLANILHA.exists():
            origem = "cópia local"
        elif not local and _baixa_do_bucket():
            origem = "planilha do hub"
    if origem is None:
        src = _latest_emb_matrizes()
        shutil.copy2(src, PLANILHA)
        origem = f"planilha do haras ({src.name})"
        semear = True
    print(f"[embrioes] base: {origem}")

    wb = openpyxl.load_workbook(PLANILHA)
    mud, fontes = [], {"base": origem}
    if not semear:
        safra = safra_vigente()
        src_est = _latest_estacao_master()
        estacao, matrizes = _ler_estacao(src_est)
        locais, src_rec = _locais_receptoras()
        try:
            nasc = _nascimentos_do_roster(date(2024, 8, 1), date.today())
            src_ros = "roster do plantel"
        except FileNotFoundError as exc:
            print(f"[embrioes] sem roster do plantel ({exc}) — nascimento só pela estação")
            nasc, src_ros = [], None
        fontes.update(estacao=src_est.name, receptoras=src_rec, roster=src_ros, safra=safra)
        mud = atualizar(wb, estacao, matrizes, locais, nasc, safra)
        print(f"[embrioes] safra {safra} · {src_est.name} · {len(mud)} mudança(s)")
        for m in mud:
            print(f"  {m['tipo']:6} {m['aba'][:26]:26} {m['animal']} — {m['detalhe']}")
    if ensaio:
        print("[embrioes] ensaio: nada gravado")
        return 0

    if not semear:
        wb.save(PLANILHA)
        wb = openpyxl.load_workbook(PLANILHA)
    hoje = date.today()
    pdfs = _pdfs(wb, hoje)
    abas = [_tabela(wb[a]) for a, *_ in PAGINAS if a in wb.sheetnames]
    spec = {
        "gerado_em": datetime.now().isoformat(timespec="seconds"),
        "fontes": fontes,
        "mudancas": mud,
        "abas": abas,
        "xlsx": {"obj": OBJ_PLANILHA,
                 "arquivo": f"EMBRIÕES E MATRIZES {hoje:%d-%m-%Y}.xlsx"},
        "pdfs": pdfs,
    }
    SPEC.parent.mkdir(parents=True, exist_ok=True)
    SPEC.write_text(json.dumps(spec, ensure_ascii=False, indent=1, default=str),
                    encoding="utf-8")
    resumo = ", ".join(f"{a['aba']}: {len(a['linhas'])}" for a in abas)
    print(f"[embrioes] {resumo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
