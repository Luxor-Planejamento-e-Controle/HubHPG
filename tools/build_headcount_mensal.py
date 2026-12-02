"""Headcount de fim de mês por local (animais + receptoras) — a série da aba
Plantel > Visualização de dados.

A conta é a do slide de headcount do comitê, sem cópia de regra: o fechamento do
mês (`_fechamento_do_mes`), as receptoras daquele fechamento
(`_receptoras_do_fechamento`) e `headcount_de` com o último dia do mês. É o mesmo
número que vai ao comitê e à semanal.

Saída: bases/plantel_headcount.json, publicado como `plantel.headcount.json` no
bucket privado. O prefixo `plantel` faz a policy de leitura do storage usar
hub_can('plantel'): quem vê a aba, vê a série — sem migration.

Mês já publicado não é recontado (passado fixo, como o comitê): o arquivo do
bucket é baixado antes e só entram os meses que faltam. `--refazer` reconta tudo.

Uso:
    python tools/build_headcount_mensal.py             # conta e grava o json local
    python tools/build_headcount_mensal.py --publicar  # + baixa o publicado antes e sobe
    python tools/build_headcount_mensal.py --refazer --publicar
    python tools/build_headcount_mensal.py --com-terceiros --publicar
        # soma DE TERCEIRO da fazenda/arrendamento aos meses já publicados, sem
        # recontar o resto (uma vez, no notebook: precisa dos fechamentos antigos)
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "scripts"))

SAIDA = REPO / "bases" / "plantel_headcount.json"
DESTINO = "plantel.headcount.json"
ORDEM = ("FAZENDA", "ARRENDAMENTO", "CTE", "CENTRAL", "SOCIO")


# Primeiro mês da série. Até jan/2024 o fechamento não traz o mês no nome do
# arquivo (`..._PAO_GRANDE_.xlsx`); ver _fechamento_sem_rotulo. Era jan/2024; foi a
# jan/2022 em 30/11/2026 para o plantel médio de 2022 e 2023 nos slides de orçado ×
# realizado por ano do comitê (receptoras antigas: _receptoras_antigas).
# Na Azure o espelho do Drive só tem as duas últimas estações: os meses antigos
# entram uma vez pelo notebook (--publicar) e ficam fixos no bucket.
INICIO = (2022, 1)


def _meses(hoje: date):
    """De INICIO até o mês passado: o mês corrente ainda não fechou."""
    a, m = INICIO
    while (a, m) < (hoje.year, hoje.month):
        yield a, m
        a, m = (a + 1, 1) if m == 12 else (a, m + 1)


RX_SUFIXO_MES = re.compile(r"_[A-Z]{3}_\d{2}$")


def _receptoras_para(src: Path):
    """Arquivo de receptoras daquele fechamento: o de prefixo mais recente que não
    passa do prefixo do fechamento — a regra do comitê (`_receptoras_do_fechamento`),
    com o nome aceito mais largo. Em 2025 o haras salvou variantes ('... USAR
    ESSA.xlsx', '... RECEPTORAS .xlsx') que o padrão do comitê não pega, e abr/mai/25
    saíam com as receptoras de março. Cópia de trabalho ('EDITAR', sufixo _MES_AA)
    continua fora. Para 2026 o resultado é o mesmo arquivo do slide."""
    import build_comite as bc
    pref = bc.RE_PREFIXO_DATA.match(src.name)
    if not pref:
        return bc._receptoras_do_fechamento(src)
    # Desde nov/2026 o mês do conteúdo vem no fim do nome ('..._RECEPTORAS_OUT_26') e
    # manda — a mesma regra do comitê (build_comite.RX_MES_NO_NOME). Antes disso o
    # sufixo _MES_AA era cópia de trabalho e ficava fora; continua fora no prefixo.
    mes = bc.mes_do_nome(src)
    if mes:
        do_mes = [f for d in bc._estacao_dirs() for f in d.glob("*PLANTEL ARRENDAMENTOS E RECEPTORAS*.xlsx")
                  if not f.name.startswith("~$") and "EDITAR" not in f.name.upper()
                  and bc.mes_do_nome(f) == mes]
        if do_mes:
            return max(do_mes, key=lambda f: f.stat().st_mtime)
    limite, cands = pref.group(1), []
    for d in bc._estacao_dirs():
        for f in d.glob("*PLANTEL ARRENDAMENTOS E RECEPTORAS*.xlsx"):
            mm = bc.RE_PREFIXO_DATA.match(f.name)
            nome = f.stem.strip().upper()
            if (f.name.startswith("~$") or not mm or mm.group(1) > limite
                    or "EDITAR" in nome or RX_SUFIXO_MES.search(nome)):
                continue
            cands.append((mm.group(1), f.stat().st_mtime, f))
    return max(cands)[2] if cands else None


# O nome do fechamento sem mês mudou de grafia: '220208_CONTROLE DE PLANTEL_PAO
# GRANDE.xlsx' (início de 2022), '220310_CONTROLE_DE_PLANTEL_PAO_GRANDE.xlsx',
# '220607_..._PAO_GRANDE_.xlsx'. Só o nome LIMPO vale: as cópias '_validado',
# '_PBI', 'REAVALIAÇÃO - PARA EDUARDO', '_2' ficam fora.
RX_FECHAMENTO_SEM_ROTULO = re.compile(r"^\d{6}_CONTROLE[ _]DE[ _]PLANTEL[ _]PAO[ _]GRANDE[ _]*\.xlsx$", re.I)


def _fechamento_sem_rotulo(ano: int, m: int):
    """Até jan/2024 o haras salvava o fechamento sem o mês no nome
    ('240206_CONTROLE_DE_PLANTEL_PAO_GRANDE_.xlsx'), e `_fechamento_do_mes` só acha
    '..._JAN_24'. Sem arquivo rotulado, vale o primeiro sem rótulo gerado no mês
    seguinte: o de 06/02/2024 tem MOVIMENTAÇÕES até 02/02, o de 04/01 fecha dez/23."""
    import build_comite as bc
    a2, m2 = (ano + 1, 1) if m == 12 else (ano, m + 1)
    limpos = lambda a, mm: [f for d in bc._estacao_dirs()
                            for f in d.glob(f"{a % 100:02d}{mm:02d}??_CONTROLE*PLANTEL*.xlsx")
                            if RX_FECHAMENTO_SEM_ROTULO.match(f.name)]
    cands = limpos(a2, m2)
    if cands:
        return min(cands, key=lambda f: f.name)
    # nov/2022 e nov/2023 não têm arquivo em dezembro: vale o último do próprio mês
    # (30/11/2022, 30/11/2023)
    cands = limpos(ano, m)
    return max(cands, key=lambda f: f.name) if cands else None


def _receptoras_antigas(src: Path) -> tuple[dict, str]:
    """Receptoras de um fechamento anterior ao `PLANTEL ARRENDAMENTOS E RECEPTORAS`
    (que começa em set/2023): ({LOCAL: n}, fonte).

    - abr–ago/2023: `PLANTEL DE RECEPTORAS PAO GRANDE.xlsx` (aba RECEPTORAS, colunas
      RECEPTORA/STATUS/LOCAL), o de prefixo mais recente até o do fechamento;
    - antes disso: a aba RECEPTORAS do próprio fechamento, que até mar/2023 era
      mantida mês a mês (174 → 191 → 206 em jun/set/dez de 2022) — depois congelou.
    Conta como hoje: prenha ou vazia (e STATUS PLANTEL = PLANTEL na aba antiga), na
    fazenda ou num arrendamento. O LOCAL da fazenda vem 'PAO GRANDE' ou 'FAZENDA PAO
    GRANDE'; o do arrendamento, o nome de cada época (SANTO ONOFRE em 2022)."""
    import openpyxl
    import build_comite as bc
    from PGSemanalReport import _norm
    limite = bc.RE_PREFIXO_DATA.match(src.name).group(1)
    cands = []
    for d in bc._estacao_dirs():
        for f in d.glob("*PLANTEL DE RECEPTORAS PAO GRANDE*.xlsx"):
            mm = bc.RE_PREFIXO_DATA.match(f.name)
            if not f.name.startswith("~$") and mm and mm.group(1) <= limite:
                cands.append((mm.group(1), f.name, f))
    arquivo, aba, linha_cab = (max(cands)[2], "RECEPTORAS", None) if cands else (src, None, None)

    def local_do(v):
        loc = _norm(v)
        if loc in ("PAO GRANDE", "FAZENDA PAO GRANDE"):
            return "FAZENDA PAO GRANDE"
        return loc if loc.startswith("ARRENDAMENTO") else None

    out: dict = {}
    wb = openpyxl.load_workbook(arquivo, read_only=True, data_only=True)
    try:
        ws = wb[aba] if aba else next(wb[n] for n in wb.sheetnames if _norm(n) == "RECEPTORAS")
        col = None
        for r in ws.iter_rows(values_only=True):
            cab = [_norm(c) for c in r]
            if col is None:
                if "LOCAL" in cab and "STATUS" in cab:
                    col = {"local": cab.index("LOCAL"), "status": cab.index("STATUS"),
                           "plantel": cab.index("STATUS PLANTEL") if "STATUS PLANTEL" in cab else None}
                continue
            if len(r) <= max(col["local"], col["status"]):
                continue
            st = _norm(r[col["status"]])
            if not (st.startswith("PRENHA") or st.startswith("VAZIA")):
                continue
            if col["plantel"] is not None and _norm(r[col["plantel"]]) != "PLANTEL":
                continue
            loc = local_do(r[col["local"]])
            if loc:
                out[loc] = out.get(loc, 0) + 1
    finally:
        wb.close()
    return out, (arquivo.name if aba else f"{src.name} (aba RECEPTORAS)")


def conta(ano: int, m: int) -> dict | None:
    import build_comite as bc
    from PGSemanalReport import headcount_de

    src = bc._fechamento_do_mes(ano, m) or _fechamento_sem_rotulo(ano, m)
    if src is None:
        return None
    rec = _receptoras_para(src)
    fim = date(ano + m // 12, m % 12 + 1, 1) - timedelta(days=1)
    # Sem o arquivo de receptoras (antes de set/2023), as receptoras vêm das fontes
    # antigas — nunca do arquivo mais recente, que é o que headcount_de leria com None
    # (era assim que 2022 saía com as receptoras de hoje).
    antigas, fonte_rec = _receptoras_antigas(src) if rec is None else (None, rec.name)
    # (com o arquivo de receptoras, o arrendamento antigo entra por _receptoras_por_local)
    hc, _ = headcount_de(src, rec, fim, receptoras=antigas)
    det = {k: v for k, v in (hc.get("detalhe") or {}).items() if k != "TOTAL GERAL"}
    locais = {k: {"animais": int(det[k]["animais"]), "receptoras": int(det[k]["receptoras"])}
              for k in [*ORDEM, *sorted(set(det) - set(ORDEM))] if k in det}
    # headcount_de já conta DE TERCEIRO na fazenda/arrendamento (30/11/2026)
    return {"locais": locais, "plantel": src.name, "receptoras": fonte_rec,
            "terceiros_incluidos": TERCEIROS_REGRA, "terceiros_por": "conta"}


# Versão da regra de terceiro (PGSemanalReport.terceiros_que_contam). Mudou a regra,
# sobe o número: o --com-terceiros desfaz a soma antiga e refaz. A 1 (30/11/2026,
# 18h) contava a HORAH DA PAO GRANDE 2 duplicada e o JAGUNCO doado em jan/24; a 2
# tira linha duplicada e quem saiu.
TERCEIROS_REGRA = 2


def _arquivo(nome: str):
    """O mesmo fechamento que o mês publicado usou, pelo nome."""
    import build_comite as bc
    for d in bc._estacao_dirs():
        f = d / nome
        if f.exists():
            return f
    return None


def soma_terceiros(chave: str, reg: dict) -> int:
    """Põe DE TERCEIRO num mês já publicado SEM recontar o resto (--com-terceiros).

    A série é passado fixo: recontar tudo com as regras de hoje mudava meses que
    nada têm a ver com terceiros (out/26 Fazenda 61 → 66, mai/26 Arrendamento 3 → 5,
    pelas regras de embrião nascido e sociedade pendente que vieram depois). Aqui só
    entra o que a regra nova acrescenta — BABEL, DENGOSA, CAMORRA e BEGONIA na
    fazenda, ago/25 a mar/26. Devolve quantos somou; marca o mês para não somar
    duas vezes."""
    from PGSemanalReport import _bucket_do_local, _norm, _plantel_por_status, terceiros_que_contam
    ano, m = map(int, chave.split("-"))
    src = _arquivo(reg.get("plantel") or "")
    if src is None:
        import build_comite as bc
        src = bc._fechamento_do_mes(ano, m) or _fechamento_sem_rotulo(ano, m)
    if src is None:
        raise FileNotFoundError(f"fechamento de {chave} ({reg.get('plantel')}) não encontrado")
    fim = date(ano + m // 12, m % 12 + 1, 1) - timedelta(days=1)
    pp = _plantel_por_status(src, fim)
    terc = terceiros_que_contam(pp["descartadas"], {_norm(l["nome"]) for l in pp["linhas"]})
    por = {}
    for d in terc:
        rot = _bucket_do_local(_norm(d["local"]))[0]
        por[rot] = por.get(rot, 0) + 1
    locais = reg.setdefault("locais", {})
    # soma de uma regra anterior: desfaz antes de somar de novo
    if reg.get("terceiros_incluidos"):
        for rot, n in (reg.get("terceiros") or {}).items():
            alvo = locais.get(rot) or {}
            alvo["animais"] = int(alvo.get("animais", 0)) - int(n)
    for rot, n in por.items():
        alvo = locais.setdefault(rot, {"animais": 0, "receptoras": 0})
        alvo["animais"] = int(alvo.get("animais", 0)) + n
    reg["terceiros_incluidos"] = TERCEIROS_REGRA
    reg["terceiros_por"] = "soma"
    reg.pop("terceiros", None)
    if por:
        reg["terceiros"] = por
    return sum(por.values())


def main() -> int:
    args = set(sys.argv[1:])
    publicar, refazer = "--publicar" in args, "--refazer" in args

    atual = {"meses": {}}
    if publicar and not refazer:
        import publish_hub
        url, key = publish_hub.env()
        if publish_hub.baixa(url, key, DESTINO, SAIDA):
            atual = json.loads(SAIDA.read_text(encoding="utf-8"))
    elif SAIDA.exists() and not refazer:
        atual = json.loads(SAIDA.read_text(encoding="utf-8"))

    meses = dict(atual.get("meses") or {})
    novos, sem, erros = [], [], {}
    for ano, m in _meses(date.today()):
        chave = f"{ano}-{m:02d}"
        if chave in meses:
            continue
        try:
            r = conta(ano, m)
        except Exception as e:          # um mês ruim não derruba a série
            erros.setdefault(str(e), []).append(chave)
            continue
        if r is None:
            sem.append(chave)
            continue
        meses[chave] = r
        tot = sum(v["animais"] + v["receptoras"] for v in r["locais"].values())
        novos.append(chave)
        print(f"  [headcount] {chave}: {tot} ({r['plantel']})")

    # --recontar-receptoras=2024-01,2024-02: troca só as receptoras desses meses
    # publicados, com a regra de hoje (o arrendamento SANTO ONOFRE entrou em
    # 30/11/2026 e jan/24 tinha 94 receptoras lá). Animais ficam como publicados.
    rr = next((a.split("=", 1)[1] for a in args if a.startswith("--recontar-receptoras=")), "")
    for chave in [c.strip() for c in rr.split(",") if c.strip()]:
        reg = meses.get(chave)
        if not reg:
            erros.setdefault("recontar receptoras: mês fora da série", []).append(chave)
            continue
        try:
            from PGSemanalReport import _bucket_do_local, _receptoras_por_local
            src = _arquivo(reg.get("receptoras") or "")
            if src is None:
                raise FileNotFoundError(reg.get("receptoras"))
            por = {}
            for loc, n in _receptoras_por_local(src).items():
                b = _bucket_do_local(loc)
                if b:
                    por[b[0]] = por.get(b[0], 0) + n
            locais = reg.setdefault("locais", {})
            antes = {k: v.get("receptoras", 0) for k, v in locais.items()}
            for rot in set(locais) | set(por):
                locais.setdefault(rot, {"animais": 0, "receptoras": 0})["receptoras"] = por.get(rot, 0)
            novos.append(chave)
            print(f"  [headcount] {chave}: receptoras {antes} -> {por}")
        except Exception as e:
            erros.setdefault(f"recontar receptoras: {e}", []).append(chave)

    if "--com-terceiros" in args:
        for chave, reg in sorted(meses.items()):
            if not reg or reg.get("terceiros_incluidos") == TERCEIROS_REGRA:
                continue
            if reg.get("terceiros_por") == "conta":
                # contado inteiro com uma regra antiga: não há soma pra desfazer
                print(f"  [headcount] {chave}: contado com a regra de terceiro "
                      f"{reg.get('terceiros_incluidos')} — conferir à mão")
                continue
            try:
                n = soma_terceiros(chave, reg)
            except Exception as e:
                erros.setdefault(f"terceiros: {e}", []).append(chave)
                continue
            novos.append(chave)
            if n:
                print(f"  [headcount] {chave}: +{n} de terceiro ({reg.get('terceiros')})")

    if sem:
        print(f"  [headcount] sem fechamento do haras: {', '.join(sem)}")
    for msg, quais in erros.items():
        print(f"  [headcount] não consegui contar {quais[0]}"
              + (f" a {quais[-1]}" if len(quais) > 1 else "") + f": {msg}")
    if not meses:
        print("  [headcount] nenhum mês contado — nada a gravar")
        return 0

    SAIDA.parent.mkdir(parents=True, exist_ok=True)
    SAIDA.write_text(json.dumps({"atualizado_em": datetime.now().isoformat(timespec="seconds"),
                                 "meses": dict(sorted(meses.items()))},
                                ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  [headcount] {len(meses)} mês(es) em {SAIDA.name}; novos: {', '.join(novos) or 'nenhum'}")

    if publicar:
        import publish_hub
        url, key = publish_hub.env()
        if not publish_hub.sobe(url, key, SAIDA, DESTINO, "application/json"):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
