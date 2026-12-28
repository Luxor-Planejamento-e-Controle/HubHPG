"""
PGSemanalReport — gera a ATUALIZAÇÃO SEMANAL do Haras Pão Grande a partir das
fontes REORGANIZADAS do Drive (layout 2026-07).

Substitui o pipeline antigo (PGSemanalExtractor/_pg_semanal), que apontava pra
paths e modelos de planilha que não existem mais.

Fontes (ver memória project-hpg-semanal):
  - Headcount   : ATUALIZACAO SEMANAL/CONTROLE PLANTEL.xlsx  aba CONTAGEM (pré-agregada)
  - Receptoras  : idem, aba 'RECEPTORAS ' (censo; filtro do report a definir)
  - Produção    : REPRODUÇÃO/ESTAÇÃO DE MONTA/Estação 2025-2026/{YYMMDD} ESTACAO DE MONTA.xlsx
                  aba ESTAÇÃO (confirmado = coluna '+ / -' == 'OK'; data = TE + 15 dias)
  - Movimentação: PLANILHAS SEMANAIS/SAIDA E ENTRADA DE ANIMAIS - MODELO ENVIAR NO GRUPO.xlsx
  - Comerciais  : REPRODUÇÃO/EMBRIOES A ENTREGAR - A RECEBER.xlsx  abas PAINEL/ENTREGAR/RECEBER

Uso:
    python PGSemanalReport.py                 # semana termina hoje
    python PGSemanalReport.py 17/07/2026       # semana termina nessa data
    python PGSemanalReport.py 03/07/2026 17/07/2026   # janela explícita

Saída:
    - imprime as 5 seções no console, comparadas aos alvos do docx 17-07 (quando aplicável)
    - grava semanal_data.json (consumido pelo dashboard HTML)
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl

from _pg_cancelamentos import pendencias as _cancel_pendencias
from _pg_common import DRIVE_ROOT, ensure_cache

BASE_DIR = Path(__file__).resolve().parent.parent  # raiz do projeto (scripts/ fica 1 nível abaixo)

# ------------------------------------------------------------------
# Localização das fontes (layout novo do Drive)
# ------------------------------------------------------------------
# ATUALIZACAO SEMANAL é a pasta de SAÍDA do fechamento — é onde o relatório em Word é
# publicado. Puxar dado de lá é ler do lugar errado: as três planilhas que moram ali
# pertencem, por assunto, a PLANTEL, REPRODUÇÃO e VENDAS.
#
# Foi feita a varredura por substituto de CONTEÚDO e não existe: o acumulado de 61 não
# aparece em nenhuma aba da estação de monta (PLANEJAMENTO e REC. EMBR. dão 56, RESUMO
# está com as fórmulas em #REF!) nem no controle mensal (aba EMBRIOES PG é financeira;
# os 65 embriões do roster estão com a coluna SAFRA vazia); e pendência de sociedade
# não é marcada em lugar nenhum — o MAPA VENDAS é histórico de vendas, sem status.
#
# Então o que falta é MUDAR OS ARQUIVOS DE PASTA, não trocar de fonte. Cada caminho
# abaixo é uma LISTA em ordem de preferência: a pasta canônica primeiro, ATUALIZACAO
# SEMANAL só como último recurso e com aviso no run. No dia em que o haras mover os
# arquivos, o pipeline segue sozinho — e enquanto não mover, o run diz o que falta.
FALLBACK_DIR = DRIVE_ROOT / "ATUALIZACAO SEMANAL"

# Roster do plantel: assunto é PLANTEL.
CONTROLE_PLANTEL_DIRS = (DRIVE_ROOT / "PLANTEL", FALLBACK_DIR)
CONTROLE_PLANTEL_GLOB = "CONTROLE PLANTEL.xlsx"
# "EMBRIÕES E MATRIZES - MODELO ENVIAR NO GRUPO 3 <DD-MM>.xlsx" — fonte do acumulado na
# estação. Assunto é REPRODUÇÃO; já morou em PLANILHAS SEMANAIS. Sufixo de data muda
# (e mente: a cópia viva se chama "30-05" e é de agosto), então resolve por glob+mtime.
EMB_MATRIZES_DIRS = (
    DRIVE_ROOT / "REPRODUÇÃO" / "ESTAÇÃO DE MONTA",
    DRIVE_ROOT / "REPRODUÇÃO",
    FALLBACK_DIR,
)
EMB_MATRIZES_GLOB = "EMBRI*E MATRIZES*.xlsx"
# Animais para sair (hoje só sociedade pendente) — assunto é VENDAS. A pasta
# PLANILHAS PARA O EDUARDO saiu da lista: não tem nenhum arquivo desse nome.
ANIMAIS_SAIR_DIRS = (
    DRIVE_ROOT / "VENDAS" / "SAIDA DE ANIMAIS VENDIDOS",
    FALLBACK_DIR,
)
ANIMAIS_SAIR_GLOB = "Animais para sair*.xlsx"

EMB_COMERCIAIS = DRIVE_ROOT / "REPRODUÇÃO" / "EMBRIOES A ENTREGAR - A RECEBER.xlsx"
ESTACAO_MONTA_BASE = DRIVE_ROOT / "REPRODUÇÃO" / "ESTAÇÃO DE MONTA"
# O plantel e as receptoras vivem em PLANTEL/Estação <ano>-<ano>, e a copia de
# trabalho MUDA DE PASTA quando a estacao vira: em 21/08/2026 os arquivos "EDITAR
# SETEMBRO" passaram para "Estação 2026-2027", porque setembro abre estacao nova.
# Olhar so a pasta da estacao corrente fez o pipeline concluir que os arquivos tinham
# sido apagados e cair numa copia congelada de 05/08. Varremos TODAS as pastas de
# estacao e ficamos com o mais recente — aqui frescor e o que importa.
PLANTEL_DIR_BASE = DRIVE_ROOT / "PLANTEL"
PLANTEL_ESTACAO_GLOB = "Estação *"
RECEPTORAS_DIR = PLANTEL_DIR_BASE / "Estação 2025-2026"   # so p/ mensagens de erro
# Mapa de Vendas — quem consome é o deck do comitê (tools/build_comite.py),
# não o fechamento semanal. Cheguei a tratar como constante morta por não achar
# uso neste módulo; o uso está no outro.
MAPA_VENDAS_BASE = DRIVE_ROOT / "VENDAS" / "MAPAS DE VENDAS"


def _mapa_vendas_dir() -> Path:
    """Pasta de estação do MAPA DE VENDAS que tem o arquivo mais novo.

    Era fixa em 'Estação 2025-2026' e envelheceu na virada: em 21/09/2026 a pasta
    'Estação 2026-2027' já tinha o 260902_PG_Mapa Vendas.xlsx (04/09) com duas
    vendas que a cópia velha não tem — a última venda lá é de 30/07/2026 contra
    27/08/2026 na nova. O mapa é cumulativo desde 2020, então a pasta da safra
    corrente contém o histórico inteiro; o que muda é só até onde ele vai."""
    if not MAPA_VENDAS_BASE.exists():
        return MAPA_VENDAS_BASE
    cands = []
    for d in MAPA_VENDAS_BASE.glob("Estação *"):
        if not d.is_dir():
            continue
        arqs = [f for f in d.glob("*_PG_Mapa Vendas.xlsx") if not f.name.startswith("~$")]
        if arqs:
            cands.append((max(f.name[:6] for f in arqs), d))
    if not cands:
        return MAPA_VENDAS_BASE / "Estação 2025-2026"
    return max(cands)[1]


MAPA_VENDAS_DIR = _mapa_vendas_dir()
# CONTROLE_DE_PLANTEL mensal (STATUS PLANTEL, SAIDAS-ENTRADAS, MOVIMENTAÇÕES)
CONTROLE_MENSAL_DIR = RECEPTORAS_DIR

HIST_HEADCOUNT = BASE_DIR / "_cache" / "headcount_history.json"
HIST_SNAPSHOTS = BASE_DIR / "_cache" / "semanal_snapshots.json"

# Estado em disco (_cache/*): snapshots, histórico de headcount, linhas arquivadas,
# piso do acumulado e os registros cumulativos. Toda gravação passa por
# _grava_estado, e build_report(congela=False) desliga todas — é o modo de quem roda
# semana passada só para conferir. Em 18/09/2026 o PGSemanalValidar chamou
# build_report nas 29 semanas do docx e cada chamada congelou a semana com as
# planilhas DAQUELE dia: fevereiro a setembro ficaram com o mesmo headcount, o mesmo
# roster e as mesmas linhas arquivadas.
_CONGELA = True


def _grava_estado(alvo: Path, obj, indent: int = 2) -> bool:
    if not _CONGELA:
        return False
    alvo.parent.mkdir(parents=True, exist_ok=True)
    alvo.write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")
    return True

# Virada de estacao ANCORADA NA DATA da liberacao em que a safra nova passa a
# valer: a interseason (as duas safras convivendo no relatorio) acaba na PRIMEIRA
# liberacao de setembro — 04/09/2026, combinado com o Arthur nessa data. Era uma
# constante editada a mao (mexida em 31/08/2026), o que fazia a safra do
# relatorio depender de quando alguem editou este arquivo, e nao da semana que
# esta sendo fechada.
VIRADAS_DE_SAFRA = (
    (date(2026, 9, 4), "2026/2027"),
    (date(2025, 9, 5), "2025/2026"),
)


def safra_vigente(quando: date | None = None) -> str:
    d = quando or date.today()
    for inicio, safra in VIRADAS_DE_SAFRA:
        if d >= inicio:
            return safra
    return VIRADAS_DE_SAFRA[-1][1]


SAFRA_ATUAL = safra_vigente()


def _safra_da_data(d: date) -> str:
    """Safra (estação de monta) de uma data: agosto a julho, como a coluna ESTAÇÃO da
    planilha do haras (IA de 12/08/2026 já é 2026/2027). Não confundir com
    VIRADAS_DE_SAFRA, que marca quando o RELATÓRIO trocou de safra."""
    return f"{d.year}/{d.year + 1}" if d.month >= 8 else f"{d.year - 1}/{d.year}"


def _safra_valida(txt) -> bool:
    """'2026/2027': dois anos consecutivos. Em 16/10/2026 o haras preencheu a coluna
    ESTAÇÃO arrastando a célula e o Excel incrementou a série — '2026/2028',
    '2026/2029'... —, e as 4 confirmações da semana saíram da conta de novo."""
    m = re.fullmatch(r"(\d{4})/(\d{4})", str(txt or "").strip())
    return bool(m) and int(m.group(2)) == int(m.group(1)) + 1


def _safra_pela_gestacao(semana: str) -> str:
    """Safra do embrião de um potro que nasceu na semana `semana` e que a ESTAÇÃO não
    tem: a da data de nascimento menos ~11 meses de gestação. Em 16/10/2026 o COLINA
    PAREDAO x FAVORITO (recep 13, cobrição de nov/2025, sem linha na ESTAÇÃO) caía
    na safra do calendário e somou +1 no acumulado da 26/27 — potro que nasce no
    primeiro ano de uma safra é sempre da anterior."""
    return _safra_da_data(date.fromisoformat(semana) - timedelta(days=330))
# SAFRA_PROXIMA=None ate a proxima virada comecar a ser anunciada — com None, o
# card 'acumulado_estacao_proxima' some sozinho (ver skip em
# PGSemanalDashboard.py) em vez de nascer zerado.
SAFRA_PROXIMA = None


def _rotulo_safra(safra: str | None) -> str | None:
    """'2025/2026' -> '25/26', que e como o relatorio escreve. None (sem safra
    de transicao) passa direto — quem le isso trata None como 'sem rotulo'."""
    if not safra:
        return None
    a, b = safra.split("/")
    return f"{a[-2:]}/{b[-2:]}"
BASES_DIR = BASE_DIR / "bases"
JSON_OUT = BASES_DIR / "semanal_data.json"

# Alvo da validação em tela = a liberação do haras DAQUELA semana (o docx cuja
# data de referência é o fim da janela). Era um dicionário fixo com os números
# de 17-07-26, de quando aquele era o único relatório parseado: em 04/09/2026 a
# tela cobrava headcount 206 e receptoras 63/36/27 de julho contra o cálculo de
# setembro, e todo item aparecia divergente sem ter divergência nenhuma. Semana
# ainda não liberada não tem alvo — melhor sem comparação do que comparando com
# a semana errada.
def _docx_proximo(rep):
    """Relatório publicado com data um pouco depois do nosso fechamento.

    O haras nem sempre publica no dia do fechamento: a semana fechada em
    10/09/2026 (quinta) saiu num arquivo datado 11/09. Sem isto o placar dizia
    'sem relatório oficial nessa data' e a semana ficava sem conferência nenhuma.
    Aceita até 3 dias DEPOIS — nunca antes, que seria comparar com a semana
    passada."""
    from datetime import timedelta
    ref = date.fromisoformat(rep.semana_atual)
    for dias in (1, 2, 3):
        w = (rep.docx_ref or {}).get((ref + timedelta(days=dias)).isoformat())
        if w:
            print(f"  [placar] usando o relatório de {(ref + timedelta(days=dias)).strftime('%d/%m')} "
                  f"para conferir a semana que fechou em {ref.strftime('%d/%m')}")
            return w
    return None


def _alvos(rep) -> dict:
    w = (rep.docx_ref or {}).get(rep.semana_atual) or _docx_proximo(rep)
    if not w:
        return {}
    pr, rc, hc, sa = (w.get(k) or {} for k in ("producao", "receptoras", "headcount", "saidas"))
    return {
        "acumulado_estacao": pr.get("acumulado_estacao"),
        "confirmados_semana": pr.get("confirmados_semana"),
        "nascimentos": pr.get("nascimentos"),
        "abortos_obitos": pr.get("abortos_obitos"),
        "receptoras_total": rc.get("total"),
        "receptoras_prenhas": rc.get("prenhas"),
        "receptoras_vazias": rc.get("vazias"),
        "headcount_total": hc.get("total"),
        "headcount_fpg": hc.get("fazenda_pg"),
        "headcount_arr": hc.get("arrendamento"),
        "headcount_cte": hc.get("cte"),
        "headcount_central": hc.get("central"),
        "headcount_soc": hc.get("socio"),
        "saidas_semana": sa.get("saidas_semana"),
        "vendidos_pendentes": sa.get("vendidos_pendentes"),
        "sociedade_pendentes": sa.get("sociedade_pendentes"),
    }


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
def _norm(v) -> str:
    return str(v).strip().upper() if v is not None else ""


def _s(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _dt(v):
    # 1899/1900 não é data, é número pequeno numa célula com formato de data — em geral
    # fórmula sobre célula vazia. Em 06/11/2026 a IA da LIBRA DA PAO GRANDE x FAVORITO
    # (estação, linha 667) era '=J670-9' com a TE em branco: -9 virou 21/12/1899 e a
    # confirmação publicada saiu 05/01/1900.
    if isinstance(v, datetime):
        return v.date() if v.year > 1900 else None
    return None


def _to_num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _load(path: Path):
    cached = ensure_cache(path)
    return openpyxl.load_workbook(cached, data_only=True, read_only=True)


# {rotulo: Path} das fontes efetivamente abertas neste run — base do aviso de fonte
# velha. Sem isso, apagar a copia de trabalho faz o pipeline cair numa versao
# congelada semanas atras SEM UM RUIDO: em 21/08/2026 os dois arquivos "EDITAR
# SETEMBRO" foram apagados no meio do dia e o fechamento passou a ler receptoras de
# 05/08 e roster mensal de 13/08, publicando headcount 205 no lugar de 202.
_FONTES_USADAS: dict = {}


# Pasta de DIVULGAÇÃO, não de dado: é onde o haras deixa o que foi enviado ao grupo,
# e serve para conferir o calculado contra o publicado. Três arquivos vivos só existem
# lá hoje, então ler de lá é a situação atual — mas tem de doer, não passar batido.
FONTES_FORA_DE_LUGAR: set = set()


def _registra_fonte(rotulo: str, f: Path) -> Path:
    _FONTES_USADAS[rotulo] = f
    try:
        if FALLBACK_DIR in Path(f).parents:
            if rotulo not in FONTES_FORA_DE_LUGAR:
                print(f"  [fonte] {rotulo}: lendo de '{FALLBACK_DIR.name}', que é pasta de "
                      f"divulgação, não de dado ({Path(f).name}). Fora dela a cópia mais "
                      f"nova é de 2025 — o arquivo precisa ser movido na origem.")
            FONTES_FORA_DE_LUGAR.add(rotulo)
    except Exception:
        pass
    return f


def caminho_curto(f) -> str:
    """Caminho legível: relativo a 'PLANILHAS DE CONTROLE' quando vem do Drive.

    A raiz é um atalho (`G:\\.shortcut-targets-by-id\\1mBrSez...`) — mostrar isso
    inteiro só polui. O que identifica a fonte é a pasta dentro do Drive, porque o
    mesmo nome de arquivo existe em mais de uma (a estação de monta muda de pasta a
    cada safra). Fora do Drive, devolve o caminho como está."""
    p = Path(f)
    try:
        return str(p.relative_to(DRIVE_ROOT)).replace("\\", "/")
    except ValueError:
        try:
            return str(p.relative_to(BASE_DIR)).replace("\\", "/")
        except ValueError:
            return str(p)


def _avisar_fontes_velhas(ini: date, fim: date):
    """Lista no log as fontes salvas antes do inicio da janela. Só avisa.

    Até 09/10/2026 receptoras, controle mensal e roster BLOQUEAVAM o fechamento.
    Naquela sexta a agenda das 09:00 rodou antes de a Ana salvar as receptoras
    (09:30), e três pedidos seguidos saíram "falhou" sem nada que se pudesse fazer
    pelo hub. Decisão do Arthur: lê o arquivo mais novo que existir e publica.
    Rodar de novo na mesma semana atualiza o snapshot, então quem salvar a
    planilha depois só precisa clicar de novo."""
    velhas = []
    for rotulo, f in sorted(_FONTES_USADAS.items()):
        try:
            m = datetime.fromtimestamp(f.stat().st_mtime).date()
        except OSError:
            continue
        if m < ini:
            velhas.append((rotulo, f.name, m))
    if not velhas:
        return
    print(f"  [fontes] {len(velhas)} fonte(s) sem alteração na janela "
          f"({ini.strftime('%d/%m')}-{fim.strftime('%d/%m')}), lidas como estão:")
    for rotulo, nome, m in velhas:
        print(f"    - {rotulo}: {nome} (salvo em {m.strftime('%d/%m/%Y')})")


def _latest_by_mtime(folder: Path, pattern: str) -> Path:
    """Arquivo mais recente por MTIME (data de modificação real). Inclui as cópias
    'EDITAR ...' — o operador trabalha nelas (versão viva), então são as MAIS frescas.
    Os arquivos {YYMMDD} congelados são snapshots antigos."""
    cands = [f for f in folder.glob(pattern) if not f.name.startswith("~$")]
    if not cands:
        raise FileNotFoundError(f"Nenhum arquivo {pattern} em {folder}")
    return max(cands, key=lambda f: f.stat().st_mtime)


# Arquivos ainda resolvidos na pasta de saída — o run avisa no fim.
_NA_PASTA_DE_SAIDA: list = []


def _tem_aba(f: Path, aba: str) -> bool:
    """Só os nomes das abas — não carrega célula nenhuma nem passa pelo cache."""
    try:
        wb = openpyxl.load_workbook(f, read_only=True)
    except Exception:
        return False
    try:
        return aba in wb.sheetnames
    finally:
        wb.close()


def _resolver(pattern: str, dirs, rotulo: str, requer_aba: str | None = None) -> Path:
    """Primeiro diretório da lista que tenha o arquivo; dentro dele, o mais recente por
    mtime. A ordem é intencional (pasta canônica antes do fallback), então NÃO compare
    mtime entre diretórios: a cópia velha no lugar certo ganha da nova no lugar errado
    — é assim que a migração acontece sozinha quando alguém move o arquivo.

    `requer_aba` existe porque casar o nome não basta. O glob do Windows é
    case-insensitive e 'Animais para sair*.xlsx' casa o legado 'ANIMAIS PARA SAIR OU
    BUSCAR - ATUALIZADA 02-01-25.xlsx', de 2025 e com outro layout — a pasta canônica
    tinha um homônimo velho. Candidato sem a aba esperada é descartado, com aviso: um
    arquivo com o nome certo e a estrutura errada não pode virar fonte em silêncio."""
    tentadas, recusados = [], []
    for d in dirs:
        tentadas.append(str(d))
        if not d.exists():
            continue
        cands = sorted((f for f in d.glob(pattern) if not f.name.startswith("~$")),
                       key=lambda f: f.stat().st_mtime, reverse=True)
        for f in cands:
            if requer_aba and not _tem_aba(f, requer_aba):
                recusados.append(f"{f.name} (sem aba {requer_aba!r})")
                continue
            if recusados:
                print(f"  [fontes] {rotulo}: ignorado(s) {'; '.join(recusados)}")
            # o roster é resolvido 5x no run (headcount, doadoras, conferência...);
            # o aviso é sobre o ARQUIVO, então registra uma vez só
            if d == FALLBACK_DIR and (rotulo, f.name) not in {
                    (r, n) for r, n, _ in _NA_PASTA_DE_SAIDA}:
                _NA_PASTA_DE_SAIDA.append((rotulo, f.name, dirs[0]))
            return _registra_fonte(rotulo, f)
    detalhe = (" | recusados: " + "; ".join(recusados)) if recusados else ""
    raise FileNotFoundError(
        f"Nenhum {pattern!r} ({rotulo}) em: " + " | ".join(tentadas) + detalhe)


def _avisar_pasta_de_saida():
    """Fecha o run listando o que ainda sai da pasta de publicação e pra onde deveria
    ir. Sem isso a dependência some de vista e ninguém move o arquivo."""
    if not _NA_PASTA_DE_SAIDA:
        return
    print(f"  [fontes] {len(_NA_PASTA_DE_SAIDA)} arquivo(s) ainda lidos de "
          f"{FALLBACK_DIR.name} (pasta de publicação, não de dado):")
    for rotulo, nome, destino in _NA_PASTA_DE_SAIDA:
        print(f"    - {rotulo}: {nome}  ->  mover para {destino.name}")


def _controle_plantel() -> Path:
    return _resolver(CONTROLE_PLANTEL_GLOB, CONTROLE_PLANTEL_DIRS, "roster do plantel",
                     requer_aba="PLANTEL")


def _estacao_dirs() -> list:
    """Pastas de estacao do PLANTEL, da mais nova para a mais velha."""
    if not PLANTEL_DIR_BASE.exists():
        return []
    return sorted((d for d in PLANTEL_DIR_BASE.glob(PLANTEL_ESTACAO_GLOB) if d.is_dir()),
                  reverse=True)


def _latest_no_plantel(pattern: str, rotulo: str) -> Path:
    """Arquivo que casa o padrao em QUALQUER pasta de estacao, preferindo a CÓPIA
    DE TRABALHO.

    O mesmo mês vive em duas cópias irmãs: '..._AGO_26.xlsx' é o FECHAMENTO de
    agosto, congelado, e '..._EDITAR OUTUBRO_..._AGO_26.xlsx' é onde o haras
    lança o que acontece agora. Escolher por mtime pega quem salvou por último e
    troca de fonte no meio do caminho: em 04/09/2026 a semana fechava 24/24 pela
    cópia de trabalho e, depois de alguém salvar o fechamento de agosto, a MESMA
    semana passou a 16/24 — sem NASDAQ (01/09), sem a saída da POTRA MORENA
    (01/09) nem da ADRENALINA (04/09), porque nenhuma delas é evento de agosto.
    Semanal precisa do estado de HOJE, então cópia de trabalho manda; o
    fechamento mensal é o oposto e por isso o módulo de plantel ignora as
    'EDITAR' (ver tools/seed_plantel_hub.py).
    """
    cands = [f for d in _estacao_dirs() for f in d.glob(pattern)
             if not f.name.startswith("~$")]
    if not cands:
        raise FileNotFoundError(
            f"Nenhum {pattern!r} ({rotulo}) em: "
            + " | ".join(str(d) for d in _estacao_dirs()))
    trabalho = [f for f in cands if "EDITAR" in f.name.upper()]
    return _registra_fonte(rotulo, max(trabalho or cands, key=lambda f: f.stat().st_mtime))


def _latest_estacao_master() -> Path:
    """Master da estação de monta, na pasta 'Estação <ano>-<ano>' certa.

    Era fixo em 'Estação 2025-2026'. Na virada de safra o haras passa a atualizar o
    arquivo em 'Estação 2026-2027', e esse caminho fixo nunca ia ver — igual ao bug
    já corrigido pro roster/receptoras (ver comentário de PLANTEL_ESTACAO_GLOB).
    Mesma solução: varre TODAS as pastas de safra e fica com a mais nova por mtime."""
    if not ESTACAO_MONTA_BASE.exists():
        raise FileNotFoundError(f"Pasta não encontrada: {ESTACAO_MONTA_BASE}")
    dirs = sorted((d for d in ESTACAO_MONTA_BASE.glob("Estação *") if d.is_dir()),
                  reverse=True)
    # Sufixo livre depois de 'ESTACAO DE MONTA', como no comitê: em 19/11/2026 a cópia
    # de trabalho virou '261101_ EDITAR ESTACAO DE MONTA_2026_2027_NOV.xlsx', o glob
    # exato não a via e a semanal leu o '261201_ EDITAR' de 17/11 — sem as duas
    # confirmações da semana (956 e 551): 0 e acumulado 12 contra 02 e 14 do haras.
    # Cópia EDITAR primeiro: os fechados do mês (SET, OUT) também são regravados
    # e podem ficar com mtime mais novo sem ser onde o haras lança.
    cands = [f for d in dirs for f in d.glob("*ESTACAO DE MONTA*.xlsx")
             if not f.name.startswith("~$")]
    if not cands:
        raise FileNotFoundError(
            "Nenhum '*ESTACAO DE MONTA*.xlsx' (estacao de monta) em: "
            + " | ".join(str(d) for d in dirs))
    editar = [f for f in cands if "EDITAR" in f.name.upper()] or cands
    # Cópia de mês FUTURO fica fora: em 27/11/2026 o '261201_ EDITAR' (dezembro, sem
    # as linhas 956/551 de 16/11) foi salvo em 25/11, ganhou do '261101_..._NOV' no
    # mtime e o acumulado no mês caiu de 3 para 1. O prefixo AAMMDD diz o mês da cópia;
    # vale a de mês até o do fechamento. Sem prefixo legível, continua candidata.
    ref = date.fromisoformat(_SEMANA_EM_CURSO) if _SEMANA_EM_CURSO else date.today()
    def _mes_ok(f):
        m = re.match(r"(\d{2})(\d{2})\d{2}", f.name)
        return not m or (2000 + int(m[1]), int(m[2])) <= (ref.year, ref.month)
    editar = [f for f in editar if _mes_ok(f)] or editar
    return _registra_fonte("estacao de monta", max(editar, key=lambda f: f.stat().st_mtime))


def _latest_by_yymmdd(folder: Path, pattern: str, rotulo: str | None = None) -> Path:
    """Mais recente por mtime, registrado sob `rotulo`.

    O rótulo era adivinhado pelo padrão — RECEPTORAS virava 'receptoras', o resto
    virava 'controle mensal'. O comitê chama esta mesma função para o mapa de vendas,
    e o registro passava a dizer que o controle mensal era o mapa de vendas. Rótulo
    errado não muda número, mas vai direto para a auditoria, que serve exatamente
    para dizer de onde veio cada dado."""
    if rotulo is None:
        rotulo = "receptoras" if "RECEPTORAS" in pattern.upper() else "controle mensal"
    return _registra_fonte(rotulo, _latest_by_mtime(folder, pattern))


# ------------------------------------------------------------------
# Estrutura do relatório
# ------------------------------------------------------------------
@dataclass
class Report:
    semana_inicio: str
    semana_fim: str
    fontes: dict = field(default_factory=dict)
    fontes_caminhos: dict = field(default_factory=dict)  # rótulo -> caminho no Drive
    fontes_fora_de_lugar: list = field(default_factory=list)  # lidas da pasta de divulgação
    producao: dict = field(default_factory=dict)
    receptoras: dict = field(default_factory=dict)
    headcount: dict = field(default_factory=dict)
    terceiros: dict = field(default_factory=dict)
    saidas: dict = field(default_factory=dict)
    detalhe: dict = field(default_factory=dict)  # tabelas de detalhe p/ o dashboard
    eventos: dict = field(default_factory=dict)  # listas COMPLETAS datadas (filtro client-side)
    calendario: list = field(default_factory=list)  # semanas travadas p/ o seletor
    semana_atual: str = ""  # id (segunda) da semana selecionada por padrão
    snapshots: dict = field(default_factory=dict)  # snapshot por semana (histórico local)
    roster: list = field(default_factory=list)  # nomes do plantel (p/ diff saídas/entradas)
    receptoras_locais: dict = field(default_factory=dict)  # {animal: LOCAL} p/ diff de transferência
    populacao: list = field(default_factory=list)  # plantel + receptoras contadas (p/ diff saídas/entradas)
    saidas_planilha: dict | None = None  # aba SAIDAS-ENTRADAS, quando o haras preencher
    confirmed: list = field(default_factory=list)  # embriões confirmados (+/-=OK) p/ diff semanal
    docx_ref: dict = field(default_factory=dict)  # números dos relatórios oficiais (SÓ p/ validar)


# ------------------------------------------------------------------
# Seção 1 — PRODUÇÃO (master da estação de monta)
# ------------------------------------------------------------------
# Abas da planilha do grupo que compõem o acumulado.
#   (aba, fatia fixa ou None = deduzir do STATUS)
# As COLUNAS são resolvidas pelo CABEÇALHO (linha 3), nunca por índice fixo. Em
# 07/08/2026 a coluna STATUS foi apagada da aba de PAO GRANDE, tudo à direita
# andou uma casa e o índice de ESTAÇÃO passou a cair em COTA PG: nenhuma linha
# batia a safra, a fatia "pg" zerou e o acumulado caiu de 61 pra 27 sem erro
# nenhum. Cabeçalho por nome faz a planilha poder mexer coluna sem quebrar.
ABAS_ACUMULADO = (
    ("EMBRIÕES PAO GRANDE", "pg"),
    ("EMBRIOES SOCIOS - VENDIDOS", None),
)
HDR_ROW_ACUMULADO = 3  # linha do cabeçalho nas duas abas


def _sem_acento(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(s))
                   if unicodedata.category(c) != "Mn")


def _col_idx(hdr, *nomes) -> int:
    """Índice da coluna pelo nome do cabeçalho (sem acento, case-insensitive).
    Explode se não achar — coluna que sumiu tem de virar erro, não zero calado."""
    alvo = {_sem_acento(n).strip().upper() for n in nomes}
    for i, h in enumerate(hdr):
        if h is not None and _sem_acento(h).strip().upper() in alvo:
            return i
    achados = [str(h) for h in hdr if h is not None]
    raise KeyError(f"coluna {nomes[0]!r} não está no cabeçalho: {achados}")


def _latest_emb_matrizes() -> Path:
    return _resolver(EMB_MATRIZES_GLOB, EMB_MATRIZES_DIRS, "acumulado na estação",
                     requer_aba="EMBRIÕES PAO GRANDE")


def _acumulado_grupo(safra: str = SAFRA_ATUAL) -> dict:
    """Embriões vivos da safra na planilha 'EMBRIÕES E MATRIZES' — a que o haras
    manda no grupo e usa como fonte oficial do acumulado.

    Ela é um retrato do que está EM PÉ: a linha é apagada quando o embrião sai da
    conta, seja por parição (vira potro) ou por aborto. Por isso o acumulado da
    estação = linhas vivas + parições da safra. Aborto NÃO volta — é baixa
    definitiva, confirmado com o haras em 2026-07-31 (os 3 abortos da safra também
    sumiram da planilha e não entram no número oficial).

    A aba ICSI fica de fora: hoje só tem safra 2023/2024."""
    src = _latest_emb_matrizes()
    wb = _load(src)
    out = {"pg": 0, "socio": 0, "vendido": 0, "fonte": src.name,
           "chaves": set(), "linhas": []}
    for aba, fatia_fixa in ABAS_ACUMULADO:
        if aba not in wb.sheetnames:
            print(f"  [acumulado] aba {aba!r} não existe em {src.name} — fatia zerada")
            continue
        iest = ist = idoa = igar = irec = icot = isoc = idat = None
        for i, r in enumerate(wb[aba].iter_rows(values_only=True), start=1):
            if i == HDR_ROW_ACUMULADO:
                iest = _col_idx(r, "ESTACAO")
                ist = None if fatia_fixa else _col_idx(r, "STATUS")
                # as duas abas têm as mesmas colunas em posições diferentes
                # (RECEPTORA é a 5ª numa e a 4ª na outra) — resolver por nome
                idoa, igar, irec = (_col_idx(r, "DOADORA"), _col_idx(r, "GARANHÃO"),
                                    _col_idx(r, "RECEPTORA"))
                # cota e sócio não existem nas duas abas; ausentes viram None
                def _opt(*nomes):
                    try:
                        return _col_idx(r, *nomes)
                    except KeyError:
                        return None
                icot, isoc = _opt("COTA PG"), _opt("COMPRADOR/SOCIO")
                idat = _opt("DATA")
                continue
            if i <= HDR_ROW_ACUMULADO or r[1] is None or not str(r[1]).strip():
                continue
            # ESTACAO arrastada ('2026/2028', '2026/2029') vale a da data, como na aba
            # ESTAÇÃO: em 18/12/2026 NERVOSA x FAVORITO e NATUREZA x JOTA QUEST vieram
            # assim e ficavam fora do split e das chaves do grupo.
            safra_linha = _s(r[iest])
            if not _safra_valida(safra_linha) and idat is not None and _dt(r[idat]):
                safra_linha = _safra_da_data(_dt(r[idat]))
            if safra_linha != safra:
                continue
            fatia = fatia_fixa or ("vendido" if _norm(r[ist]) == "VENDIDO" else "socio")
            out[fatia] += 1
            chave = _chave_embriao(r[idoa], r[igar], r[irec])
            out["chaves"].add(chave)
            # a LINHA, não só a chave: quando o embrião pare, o haras apaga a linha e a
            # cota vai com ela. Guardada aqui, a fatia da parição é recuperável.
            out["linhas"].append({
                "chave": list(chave), "aba": aba, "fatia": fatia,
                "doadora": _s(r[idoa]), "garanhao": _s(r[igar]),
                "receptora": _s(r[irec]), "cota": (r[icot] if icot is not None else None),
                "socio": (_s(r[isoc]) if isoc is not None else None),
            })
    wb.close()
    out["total"] = out["pg"] + out["socio"] + out["vendido"]
    return out


# Animal bloqueado por pendência documental continua "pendente de saída" no sentido
# literal, mas o relatório NÃO o conta — 14/08 e 21/08 dizem "01 animal" onde temos
# MUSICA e NOBRE, e NOBRE é o único com essa observação nas duas semanas.
OBS_BLOQUEIA_SAIDA = ("FALTANDO EXAME",)


# Cotista é só CARLA ou EDUARDO. Entre parênteses também aparecem
# '(AGUARDANDO FICAR PRONTO)' e '(MAE X PAI)', que NÃO podem ser apagados.
RX_COTISTA = re.compile(r"\s*\((?:CARLA|EDUARDO)\)\s*")


def _sem_cotista(n) -> str:
    """'PARIS DA PAO GRANDE (EDUARDO)' -> 'PARIS DA PAO GRANDE'.

    O roster mensal repete a mesma linha por cotista, com o nome do cotista no
    nome. Sem tirar isso, um animal conta duas ou três vezes.

    O cotista NÃO está sempre no fim: em produto de embrião ele vem no meio,
    seguido de data e receptora — 'MACHO PROFESSORA RIOMINAS DA CACHOEIRA X
    FEITICO BANDEIRANTE (EDUARDO) 17/08/2024 RECEP 46'. Tirando só o parêntese
    final, as duas linhas (CARLA e EDUARDO) sobreviviam ao dedup e o potro
    entrava DUAS vezes no headcount. Achado em 04/09/2026 pelo Arthur, na
    conferência da lista em Excel."""
    t = RX_COTISTA.sub(" ", _norm(n))
    t = re.sub(r"\s*\([^)]*\)\s*$", "", t)
    return " ".join(t.split()).strip()


def _chave_animal(nome, mae, pai) -> tuple:
    """Identidade do animal no roster mensal: nome sem cotista + filiação.

    Nome sozinho junta dois potros distintos chamados `MACHO`. Com a data de
    nascimento na chave, `XARDA DO SALTO` viraria dois animais por causa de um dia
    de diferença digitado errado (20/09 e 21/09 de 2021)."""
    return (_sem_cotista(nome), _norm(mae), _norm(pai))


def _nucleo_nome(n) -> str:
    """Nome comparável entre planilhas. O roster chama o mesmo animal de
    'POTRA MORENA L2 X DAMASCO DA PAO GRANDE - 07/03/2025 RECEP 07 V' e o Animais para
    sair de 'FEMEA MORENA L2 X DAMASCO DA PAO GRANDE': muda o prefixo de sexo e sobra
    a data/receptora no fim. Sem normalizar, a reposição não é reconhecida e entra na
    conta de vendidos."""
    t = _norm(n)
    t = re.sub(r"^(POTRA|POTRO|FEMEA|FEMA|MACHO)\s+", "", t)
    t = re.sub(r"\s*-\s*\d.*$", "", t)
    t = re.sub(r"\s+RECEP.*$", "", t)
    return t.strip()


def _chave_embriao(doadora, garanhao, receptora) -> tuple:
    """Identidade do embrião entre a planilha do grupo e a aba ESTAÇÃO. Receptora
    normalizada porque vem '309' numa e 309.0 na outra."""
    def _rec(v):
        try:
            return str(int(float(v)))
        except (TypeError, ValueError):
            return _norm(v)
    return (_norm(doadora), _norm(garanhao), _rec(receptora))


def _mortes_do_plantel(ini: date, fim: date) -> list:
    """Óbitos registrados na aba 'CONFIRMAÇÕES, ABORTOS, MORTES' do controle mensal.

    Reunião 2026-07-31: a estação de monta só registra aborto/absorção, morte de
    receptora prenha e potro que nasce e morre em seguida. Óbito de animal já no
    plantel só aparece aqui. Colunas: B produto, C data, D observação (texto livre,
    por isso a classificação é por palavra-chave).
    """
    try:
        src = _latest_no_plantel("*CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx", "controle mensal")
    except FileNotFoundError:
        return []
    wb = _load(src)
    aba = "CONFIRMAÇÕES, ABORTOS, MORTES"
    achados = []
    for i, r in enumerate(wb[aba].iter_rows(values_only=True) if aba in wb.sheetnames
                          else [], start=1):
        if i < 3 or r[1] is None:
            continue
        d = _dt(r[2])
        if not d or not (ini <= d <= fim):
            continue
        obs = _norm(r[3])
        if "ABORT" in obs:            # aborto já vem da estação; aqui só morte
            continue
        if any(p in obs for p in ("MORREU", "MORTE", "OBITO", "MORTO")):
            achados.append({"animal": _s(r[1]), "data": d.isoformat(),
                            "ocorrencia": _s(r[3]), "origem": "plantel"})
    # Óbito lançado só na MOVIMENTAÇÕES ('ALTEROU O STATUS PARA OBITO'). Em 18/12/2026
    # o CAMORRA DO BACURI x OLIMPO (recep 534) nasceu e morreu em 17/12; a aba de
    # mortes, a PLANTEL e a ESTAÇÃO não tinham nada, e o card saía 0 e 0.
    # 'nasceu' marca o potro que nasceu e morreu: vira nascimento também (build_producao).
    vistos = {_sem_cotista(a["animal"]) for a in achados}
    plantel = {}
    if "PLANTEL" in wb.sheetnames:
        L = PLANTEL_LAYOUT_MENSAL
        for i, r in enumerate(wb["PLANTEL"].iter_rows(values_only=True), start=1):
            if i >= L["linha1"] and r[L["nome"]]:
                plantel.setdefault(_sem_cotista(r[L["nome"]]), r)
    for i, r in enumerate(wb["MOVIMENTAÇÕES"].iter_rows(values_only=True)
                          if "MOVIMENTAÇÕES" in wb.sheetnames else [], start=1):
        if i < 3 or len(r) < 5 or not r[2]:
            continue
        d, st = _dt(r[3]), _status_mov(r[4])
        if not d or not (ini <= d <= fim) or not st or not st.startswith("OBITO"):
            continue
        nome = _sem_cotista(r[2])
        if nome in vistos:
            continue
        vistos.add(nome)
        nasceu = "NASCEU" in _norm(r[4])
        lp = plantel.get(nome)
        def _col(idx):
            return _s(lp[idx]) if lp is not None and len(lp) > idx else None
        achados.append({"animal": nome, "data": d.isoformat(),
                        "ocorrencia": "NASCEU E VEIO A ÓBITO" if nasceu else "ÓBITO",
                        "origem": "movimentacoes", "nasceu": nasceu,
                        "mae": _col(COL_MENSAL_MAE), "pai": _col(COL_MENSAL_PAI),
                        "socio": _limpa_socio(_col(COL_MENSAL_NOME_SOCIO)),
                        "local": _col(PLANTEL_LAYOUT_MENSAL["local"])})
    wb.close()
    return achados


# 'ALTEROU O STATUS PARA VENDIDO E ENTREGUE - ESTAVA ...' e 'ALTEROU O STATUS DO
# PLANTEL PARA "VENDIDO E ENTREGUE"' — as duas formas que o haras escreve.
RX_STATUS_MOV = re.compile(r"ALTEROU O STATUS(?: DO PLANTEL)? PARA\s+(.*)")


def _status_mov(texto) -> str | None:
    """Status novo de uma linha da aba MOVIMENTAÇÕES, ou None se a linha não troca status."""
    m = RX_STATUS_MOV.search(_norm(texto))
    if not m:
        return None
    st = re.split(r"\s+-\s+|[.,;]|\bESTAVA\b", m.group(1))[0]
    return st.replace('"', "").strip() or None


def _status_mov_fora(st: str) -> bool:
    """Status da MOVIMENTAÇÕES que tira o animal da casa. 'VENDIDO' sozinho não:
    vendido continua na fazenda até ser entregue."""
    return any(p in st for p in ("ENTREGUE", "OBITO", "DOAD", "DEVOLVID"))


_MOV_FORA_CACHE: dict = {}
_MOV_FORA_AVISADOS: set = set()


def _saiu_pela_movimentacao() -> dict:
    """{nome sem cotista: (status, data)} de quem a ÚLTIMA troca de status na aba
    MOVIMENTAÇÕES tira da casa (entregue, óbito, doado, devolvido).

    O haras lança a movimentação e só depois atualiza a aba PLANTEL. Em 18/12/2026 a
    PITAYA DA PAO GRANDE e o LAMBADA x OLIMPO RECEP 465, entregues em 11/12 e já
    publicados como saída naquela semana, seguiam 'VENDIDO PENDENTE DE SAIDA' e
    'PLANTEL' na PLANTEL e voltaram para o headcount da Fazenda (+2) e para a lista
    de vendidos pendentes. Mesma ideia do FORA_NA_MAO, sem lista à mão."""
    src = _latest_no_plantel("*CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx", "controle mensal")
    if src in _MOV_FORA_CACHE:
        return _MOV_FORA_CACHE[src]
    wb = _load(src)
    ultimo = {}
    hoje = date.today()
    for i, r in enumerate(wb["MOVIMENTAÇÕES"].iter_rows(values_only=True)
                          if "MOVIMENTAÇÕES" in wb.sheetnames else [], start=1):
        if i < 3 or len(r) < 5 or not r[2]:
            continue
        d, st = _dt(r[3]), _status_mov(r[4])
        if not d or not st or d > hoje:
            continue
        k = _sem_cotista(r[2])
        if k not in ultimo or d >= ultimo[k][1]:
            ultimo[k] = (st, d)
    # 'Entregue' na MOVIMENTAÇÕES só vale com a SAÍDA lançada na SAIDAS-ENTRADAS: a
    # LOTERIA DA PAO GRANDE está 'VENDIDO E ENTREGUE' desde 30/10/2026 lá, segue na
    # fazenda (pendente no relatório do haras) e não tem saída. Óbito dispensa.
    saidas = set()
    for i, r in enumerate(wb["SAIDAS-ENTRADAS"].iter_rows(values_only=True)
                          if "SAIDAS-ENTRADAS" in wb.sheetnames else [], start=1):
        if i < 3 or len(r) < 6 or not r[1] or not str(r[1]).strip():
            continue
        d = _dt(r[4])
        if d and d <= hoje and _classificar_se(_norm(r[5]), _s(r[1]))[0] == "SAIDA":
            saidas.add(_sem_cotista(r[1]))
    wb.close()
    out = {k: v for k, v in ultimo.items() if _status_mov_fora(v[0])
           and (v[0].startswith("OBITO") or k in saidas)}
    _MOV_FORA_CACHE[src] = out
    return out


def _fora_pela_movimentacao(nome, status_planilha) -> tuple | None:
    """(status, data) se a MOVIMENTAÇÕES já tirou da casa um animal que a PLANTEL
    ainda conta. Avisa uma vez por animal."""
    v = _saiu_pela_movimentacao().get(_sem_cotista(nome))
    if not v:
        return None
    k = _sem_cotista(nome)
    # PLANTEL já atualizada: nada a avisar
    if k not in _MOV_FORA_AVISADOS and not _status_mov_fora(_norm(status_planilha)):
        _MOV_FORA_AVISADOS.add(k)
        print(f"  [movimentação] {k}: {v[0]} em {v[1].strftime('%d/%m/%Y')} na "
              f"MOVIMENTAÇÕES, PLANTEL ainda diz {_s(status_planilha)!r} — fora da conta")
    return v


def _acumulado_planejamento(wb) -> int:
    """Total da estação de monta = soma de 'TOTAL EMBRIÕES' REAL da aba PLANEJAMENTO,
    linhas de doadora (col0 numérica). É referência de conferência do acumulado.

    A coluna é achada pelo par de cabeçalhos — linha 2 diz PLAN/REAL e linha 3 diz o
    nome — e não por índice fixo. Estava travada em idx8, que na planilha da safra
    26/27 é o PLAN de 'VENDIDOS A ENTREGAR': somava 10 (2+1+0,5+1,5+2+0,5+0,5+2, as
    metas de venda) e o fechamento passava semanas acusando 'acumulado 1 vs 10 na
    estação de monta' como se a fonte divergisse. O REAL de TOTAL EMBRIÕES é 1 —
    igual ao nosso acumulado e ao que o haras publica."""
    if "PLANEJAMENTO" not in wb.sheetnames:
        return 0
    ws = wb["PLANEJAMENTO"]
    linhas = list(ws.iter_rows(values_only=True))
    col = None
    if len(linhas) >= 3:
        planreal, nomes = linhas[1], linhas[2]
        for i, nome in enumerate(nomes):
            if _norm(nome).startswith("TOTAL EMBRI") and _norm(planreal[i]) == "REAL":
                col = i
                break
    if col is None:
        print("  [acumulado] coluna 'TOTAL EMBRIÕES (REAL)' não encontrada na aba "
              "PLANEJAMENTO — conferência da estação de monta fica de fora")
        return 0
    total = 0.0
    for i, row in enumerate(linhas, start=1):
        if i < 4 or row[0] is None:
            continue
        if not str(row[0]).strip().isdigit():
            continue
        v = _to_num(row[col])
        if v:
            total += v
    return int(round(total))


def build_producao(rep: Report, ini: date, fim: date):
    master = _latest_estacao_master()
    rep.fontes["estacao_master"] = master.name
    wb = _load(master)
    ws = wb["ESTAÇÃO"]
    embrioes, perdas_outras_safras = [], []
    _SAFRA_PARICAO_PENDENTE.clear()
    # Embriões que o haras já pôs na planilha do grupo (as duas safras): ver o
    # "confirmado pelo grupo" no loop abaixo.
    grupo = _acumulado_grupo()
    chaves_grupo = set(grupo["chaves"])
    if SAFRA_PROXIMA:
        chaves_grupo |= _acumulado_grupo(SAFRA_PROXIMA)["chaves"]
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        if i < 3 or r[0] is None:
            continue
        safra_linha = _s(r[35])
        # Coluna ESTAÇÃO em branco: a safra sai da data da cobrição. Em 16/10/2026 as 4
        # confirmações da semana (Nº 662 a 665) vieram sem ela, e a linha caía na
        # "próxima safra" — None == SAFRA_PROXIMA, que é None fora da transição —:
        # contava como confirmada na semana e ficava fora do acumulado (8 contra 11).
        # Mal formada ('2026/2028', célula arrastada) vale o mesmo que em branco.
        if not _safra_valida(safra_linha) and _dt(r[7]):
            safra_linha = _safra_da_data(_dt(r[7]))
        # Receptora -> safra do embrião CONFIRMADO cuja parição ainda não foi
        # lançada, de QUALQUER safra. Preenchido antes do filtro de safra porque é
        # justamente a linha de fora da safra vigente que interessa: sem isto,
        # _paricoes_do_roster carimba a safra do calendário no potro que o roster
        # entrega e a parição vai parar na estação errada. Em 17/09/2026 os potros
        # das recep 453 (IA 04/10/2025) e 440 (IA 11/10/2025) — embriões da safra
        # 2025/2026, já dentro do acumulado 61 dela — subiram o acumulado da 26/27
        # de 1 para 3 contra 1 publicado pelo haras.
        if _norm(r[17]) == "OK" and not _dt(r[23]) and _s(r[11]):
            rec = _norm(_s(r[11]))
            ia_linha = _dt(r[7])
            antes = _SAFRA_PARICAO_PENDENTE.get(rec)
            # mesma receptora serve várias estações: vale a cobrição mais recente
            if not antes or (ia_linha and (not antes[1] or ia_linha > antes[1])):
                _SAFRA_PARICAO_PENDENTE[rec] = (safra_linha, ia_linha)
        # Fora da safra a linha só interessa se tiver PERDA (aborto/óbito): perda é
        # da semana em que acontece, de qualquer safra. Em 06/11/2026 o aborto de
        # MUSICA DA PAO GRANDE x IMPERIO SAPECADO (recep 56, safra 2025/2026, aborto
        # 05/11) ficava fora — 0 contra o "Abortos / óbitos: 01" do haras.
        fora_da_safra = not safra_linha or safra_linha not in (SAFRA_ATUAL, SAFRA_PROXIMA)
        if fora_da_safra and not (_dt(r[21]) or _dt(r[28])):
            continue
        ia = _dt(r[7])
        te = _dt(r[9])
        # CONFIRMADO = 15D POSITIVO, coluna M (regra do Arthur, 02/10/2026; substitui
        # a de 18/09, que lia o 60D). A aba tem a série de diagnósticos — 15D, 30D,
        # 45D, 60D (idx 12..15) — e a coluna consolidada '+ / -' (idx17). O 15D é o
        # primeiro diagnóstico e é o que o haras anuncia como "confirmado na semana";
        # pelo 60D o embrião só entrava dois meses depois, e enquanto isso o card
        # dependia do fallback pela planilha de receptoras.
        # 'NAO OK' no consolidado é baixa posterior e manda, mesmo com 15D positivo —
        # perda depois da confirmação não volta para a conta.
        consolidado = _norm(r[17])
        confirmado = consolidado == "OK" or (_s(r[12]) == "+" and consolidado != "NAO OK")
        # Sem 15D ainda, mas LAVADO '+' e já na planilha do grupo: o haras conta como
        # confirmado da semana. Em 18/12/2026 NATUREZA x JOTA QUEST DO YURI (TE 18/12,
        # recep 408) estava no relatório deles e fora daqui. Diagnóstico '-' em
        # qualquer exame derruba.
        if (not confirmado and consolidado != "NAO OK" and _s(r[10]) == "+"
                and not any((_s(r[k]) or "").startswith("-") for k in (12, 13, 14, 15))
                and _chave_embriao(r[2], r[3], r[11]) in chaves_grupo):
            confirmado = True
        # QUANDO ele conta como confirmado: no primeiro diagnóstico positivo, que é
        # o exame de 15 dias contado da TE/coleta. Era IA + 60 dias, e isso jogava
        # o embrião dois meses pra frente: em 04/09/2026 o JAVA DA PAO GRANDE x
        # XODÓ PORTEIRA AZUL (TE 19/08, LAVADO '+', 15D '+', +/-='OK') é o
        # "confirmado na semana" da liberação do haras, e caía em 09/10 aqui — a
        # semana fechava com 0 contra 1 deles. Sem TE lançada, IA+15 aproxima (a
        # coleta vem ~7 dias depois da IA).
        # Sem TE nem IA (a IA da estação é fórmula sobre a TE e some junto com ela), a
        # OVULAÇÃO (coluna I) é a data que sobra — e o 15D conta a partir dela.
        base_conf = te or ia or _dt(r[8])
        data_conf = (base_conf + timedelta(days=15)) if base_conf else None
        # Estimativa no futuro com o diagnóstico já lançado: a confirmação aconteceu
        # até o fechamento. Em 19/11/2026 as recep 956 e 551 (TE 16/11, 15D '+') davam
        # 01/12 — saíam de "Acumulado no mês (novembro)" como se fossem de dezembro.
        if confirmado and data_conf and data_conf > fim:
            data_conf = fim
        cotas = _to_num(r[5])
        # split PG / sócio / vendido (defs do comitê: total produzido aberto nessas 3 fatias)
        comprador = _s(r[34])
        if cotas is not None and cotas == 0:
            fatia = "vendido"
        elif (cotas is not None and 0 < cotas < 1) or _s(r[6]):
            fatia = "socio"
        else:
            fatia = "pg"
        (perdas_outras_safras if fora_da_safra else embrioes).append({
            "doadora": _s(r[2]), "garanhao": _s(r[3]), "local": _s(r[4]),
            "cotas_pg": cotas, "socio": _s(r[6]), "fatia": fatia,
            "data_ia": ia.isoformat() if ia else None,
            "receptora": _s(r[11]),
            "confirmado": confirmado,
            "data_confirmacao": data_conf.isoformat() if data_conf else None,
            "sexo_potro": _s(r[24]), "nome_potro": _s(r[25]),
            "data_paricao": _dt(r[23]).isoformat() if _dt(r[23]) else None,
            "data_aborto": _dt(r[21]).isoformat() if _dt(r[21]) else None,
            "data_obito": _dt(r[28]).isoformat() if _dt(r[28]) else None,
            "status": _s(r[32]), "categoria": _s(r[33]), "comprador": comprador,
            "safra": safra_linha,
        })

    # o resto de build_producao e da safra corrente; a proxima entra so no acumulado
    embrioes_proxima = [e for e in embrioes if SAFRA_PROXIMA and e["safra"] == SAFRA_PROXIMA]
    embrioes = [e for e in embrioes if e["safra"] == SAFRA_ATUAL]

    _EMBRIAO_POR_RECEP.clear()
    for e in embrioes:
        if e.get("receptora"):
            _EMBRIAO_POR_RECEP[_chave_recep(e["receptora"])] = e

    def _in_week(iso):
        return bool(iso and ini <= date.fromisoformat(iso) <= fim)

    def _in_month(iso):
        if not iso:
            return False
        d = date.fromisoformat(iso)
        return d.year == fim.year and d.month == fim.month

    def _split(items):
        return {f: sum(1 for e in items if e["fatia"] == f) for f in ("pg", "socio", "vendido")}

    # ACUMULADO NA ESTAÇÃO (2026-07-31, reunião com o haras):
    #   linhas vivas da planilha "EMBRIÕES E MATRIZES" (PG + sócios) + parições da safra.
    # A planilha do grupo é o retrato do que está em pé — some a linha quando pare ou
    # aborta —, então as parições voltam pra conta e os abortos não. A estação de monta
    # sozinha não serve: só enxerga o que passou pela FPG (56 vs 61 hoje). Fica como
    # conferência em `acumulado_estacao_monta`.
    # ACUMULADO: confirmados da safra na própria aba ESTAÇÃO. Ela não apaga linha —
    # parição e aborto ficam registrados na mesma linha —, então a contagem já é
    # cumulativa. O grupo (EMBRIÕES E MATRIZES) segue sendo lido só para o split por
    # fatia e para a lista arquivada.
    rep.fontes["embrioes_matrizes"] = grupo["fonte"]
    _LINHAS_BRUTAS["grupo"] = grupo["linhas"]
    acumulado_planejamento = _acumulado_planejamento(wb)

    # "Confirmados semana" é diff contra o snapshot anterior (ver
    # _compute_confirmados_diff) e tem de enxergar as DUAS safras — o relatório
    # oficial conta confirmação nova independente de qual estação ela é (foi
    # assim que a confirmação do Java x Xodó, 1ª da safra 26/27, virou "01" pra
    # ele). Até 28/08/2026 só entrava `embrioes` (SAFRA_ATUAL, filtrado ali em
    # cima) — uma confirmação nova de safra NOVA nunca aparecia aqui, mesmo já
    # lançada na fonte, e o indicador ficava preso em 0 na transição de safra.
    confirmados = [e for e in embrioes + embrioes_proxima if e["confirmado"]]
    for e in confirmados:
        e["key"] = f"{e['doadora']}|{e['garanhao']}|{e['receptora']}|{e['data_ia']}"
    rep.confirmed = confirmados
    na_semana = []          # confirmados_semana e acumulado_mes: preenchidos por _compute_confirmados_diff
    nascimentos = [e for e in embrioes if _in_week(e["data_paricao"])]
    # aborto = embrião confirmado que não nasceu (data aborto na semana);
    # óbito = nasceu e morreu (data óbito na semana). (absorção = perda pré-60d, não confirmada)
    # PERDA conta na semana em que acontece, venha da safra que vier: a próxima
    # (embrioes_proxima) e as anteriores (perdas_outras_safras) entram aqui e SÓ aqui —
    # o acumulado da safra corrente continua lendo `embrioes`.
    perdas = embrioes + embrioes_proxima + perdas_outras_safras
    abortos = [e for e in perdas if e["confirmado"] and _in_week(e["data_aborto"])]
    obitos = [e for e in perdas if _in_week(e["data_obito"])]
    # óbito de animal já no plantel não passa pela estação — vem do controle mensal
    mortes_plantel = _mortes_do_plantel(ini, fim)
    if mortes_plantel:
        print(f"  [produção] +{len(mortes_plantel)} óbito(s) da aba "
              f"'CONFIRMAÇÕES, ABORTOS, MORTES' do controle mensal")

    # Parições da safra inteira (não só da semana) — voltam pro acumulado, PORQUE a
    # planilha do grupo apaga a linha de quem pariu. Quando ela ainda não foi apagada,
    # somar as duas conta o mesmo embrião duas vezes: em 17/08/2026 a parição de JAVA
    # DA PAO GRANDE x QUEBRUTO (recep 309) foi lançada na estação às 17:05 e a planilha
    # do grupo estava salva desde 14/08 com a linha viva — o acumulado pulou de 61 pra
    # 62 numa semana sem nenhuma produção nova. Descontar é o certo: enquanto o embrião
    # está nas duas listas, ele é UM.
    paridos_safra = [e for e in embrioes if e["data_paricao"]]
    ainda_no_grupo = [e for e in paridos_safra
                      if _chave_embriao(e["doadora"], e["garanhao"], e["receptora"])
                      in grupo["chaves"]]
    paridos_novos = [e for e in paridos_safra if e not in ainda_no_grupo]
    if ainda_no_grupo:
        print(f"  [acumulado] {len(ainda_no_grupo)} parição(ões) ainda listadas como "
              f"vivas em {grupo['fonte']} — contadas UMA vez, não duas:")
        for e in ainda_no_grupo:
            print(f"    - {e['doadora']} x {e['garanhao']} (recep {e['receptora']}), "
                  f"pariu {e['data_paricao']}")
    # Confirmados da safra na aba ESTAÇÃO = acumulado. Aborto não volta (baixa
    # definitiva, decidido com o haras em 2026-07-31), então sai da conta.
    confirmados_safra = [e for e in embrioes if e["confirmado"]]
    abortados = [e for e in confirmados_safra if e["data_aborto"]]
    acumulado = len(confirmados_safra) - len(abortados)
    split = {"pg": grupo["pg"], "socio": grupo["socio"], "vendido": grupo["vendido"]}
    for e in paridos_novos:
        split[e["fatia"]] = split.get(e["fatia"], 0) + 1
    if acumulado != acumulado_planejamento:
        print(f"  [produção] acumulado {acumulado} "
              f"(planilha do grupo {grupo['total']} + {len(paridos_novos)} parições) "
              f"vs {acumulado_planejamento} na estação de monta")

    # Mesma regra da safra corrente, aplicada na que comeca: vivos na planilha do
    # grupo + paricoes que ja sairam de la. Sem SAFRA_PROXIMA (fora de transicao),
    # nem le a planilha do grupo de novo — o card correspondente ja nasce None e
    # some no dashboard (skip por falta de rotulo).
    if SAFRA_PROXIMA:
        grupo_prox = _acumulado_grupo(SAFRA_PROXIMA)
        paridos_prox = [e for e in embrioes_proxima if e["data_paricao"]
                        and _chave_embriao(e["doadora"], e["garanhao"], e["receptora"])
                        not in grupo_prox["chaves"]]
        acumulado_prox = grupo_prox["total"] + len(paridos_prox)
        if acumulado_prox:
            print(f"  [acumulado] safra {SAFRA_PROXIMA} ja tem {acumulado_prox} "
                  f"(grupo {grupo_prox['total']} + {len(paridos_prox)} parições)")
    else:
        acumulado_prox = None

    rep.producao = {
        "acumulado_estacao": acumulado,
        "acumulado_estacao_proxima": acumulado_prox,
        "safra_atual": SAFRA_ATUAL,
        "safra_proxima": SAFRA_PROXIMA,
        "safra_atual_rotulo": _rotulo_safra(SAFRA_ATUAL),
        "safra_proxima_rotulo": _rotulo_safra(SAFRA_PROXIMA),
        "acumulado_estacao_split": split,
        "acumulado_estacao_monta": acumulado_planejamento,   # conferência
        "acumulado_grupo_vivos": grupo["total"],
        "acumulado_paricoes_safra": len(paridos_novos),
        "acumulado_paricoes_ainda_no_grupo": len(ainda_no_grupo),
        "acumulado_estacao_split_confirmados": _split(confirmados),  # split antigo (estação)
        "confirmados_semana": None,   # _compute_confirmados_diff
        "acumulado_mes": None,        # _compute_confirmados_diff
        "nascimentos": None,          # _nascimentos_do_roster, abaixo
        "abortos_obitos": len(abortos) + len(obitos) + len(mortes_plantel),
    }
    def _publica_nascimentos():
        rep.producao["nascimentos"] = len(rep.detalhe.get("nascimentos_semana") or [])

    def _produto(e):   # nome do animal nascido (ou descrição sexo — doadora × garanhão)
        base = f"{e.get('doadora') or ''} × {e.get('garanhao') or ''}".strip(" ×")
        sx = {"M": "Macho", "F": "Fêmea"}.get((e.get("sexo_potro") or "").upper(), e.get("sexo_potro") or "")
        return e.get("nome_potro") or (f"{sx} — {base}" if base else sx) or "--"
    rep.detalhe["confirmados_semana"] = na_semana
    _SOCIO_POR_RECEP.clear()
    for e in embrioes:
        soc = _limpa_socio(e.get("comprador")) or _limpa_socio(e.get("socio"))
        if soc and e.get("receptora"):
            _SOCIO_POR_RECEP[_norm(e["receptora"])] = soc
    # Nascimento vem do roster mensal (data + filiação). A parição lançada na aba
    # ESTAÇÃO fica como conferência: divergir significa lançamento faltando em um dos
    # dois lados, e isso tem de aparecer em vez de escolher um número calado.
    nasc_roster = _nascimentos_do_roster(ini, fim)
    # Potro que nasceu e morreu (só a MOVIMENTAÇÕES tem, ver _mortes_do_plantel): é
    # nascimento E óbito. Fica fora do Δ do headcount, nunca contou como animal.
    recs = {_chave_recep(n.get("receptora")) for n in nasc_roster if n.get("receptora")}
    nasc_obito = []
    for m in mortes_plantel:
        if not m.get("nasceu"):
            continue
        mr = RE_PRODUTO.search(_norm(m["animal"]))
        rec = mr.group(1) if mr else None
        if rec and _chave_recep(rec) in recs:
            continue
        nasc_obito.append({"produto": m["animal"], "mae": m.get("mae"), "pai": m.get("pai"),
                           "receptora": rec, "socio": m.get("socio"), "data": m["data"],
                           "local": m.get("local")})
    nasc_roster = nasc_roster + nasc_obito
    rep.producao["nascimentos_obito"] = len(nasc_obito)
    rep.producao["nascimentos_estacao"] = len(nascimentos)
    if len(nasc_roster) != len(nascimentos):
        print(f"  [nascimentos] roster mensal {len(nasc_roster)} x aba ESTAÇÃO "
              f"{len(nascimentos)} — publicando o roster (é onde o potro entra); "
              f"a diferença é parição não lançada em um dos dois")
    rep.detalhe["nascimentos_semana"] = nasc_roster
    rep.detalhe["nascimentos_estacao"] = [
        dict(e, produto=_produto(e),
             socio=_limpa_socio(e.get("comprador")) or _limpa_socio(e.get("socio")))
        for e in nascimentos]
    _publica_nascimentos()
    rep.detalhe["abortos_obitos_semana"] = abortos + obitos + mortes_plantel
    rep.detalhe["embrioes_confirmados"] = confirmados
    # listas COMPLETAS datadas (o dashboard filtra por semana no cliente)
    rep.eventos["confirmados"] = [dict(e, data=e["data_confirmacao"]) for e in confirmados if e["data_confirmacao"]]
    rep.eventos["nascimentos"] = [dict(e, data=e["data_paricao"]) for e in embrioes if e["data_paricao"]]
    rep.eventos["abortos_obitos"] = [
        dict(e, data=(e["data_aborto"] or e["data_obito"]))
        for e in perdas if (e["confirmado"] and e["data_aborto"]) or e["data_obito"]
    ]
    wb.close()


# ------------------------------------------------------------------
# Seção 2 — RECEPTORAS (censo + candidatos de filtro)
# ------------------------------------------------------------------
RECEPTORAS_LOCAIS_ATIVOS = ("PAO GRANDE", "ARRENDAMENTO CESAR FURTADO")


def build_receptoras(rep: Report):
    """Rebanho ATIVO = aba ANIMAIS do PLANTEL ARRENDAMENTOS E RECEPTORAS, filtrando
    LOCAL em (PAO GRANDE, ARRENDAMENTO CESAR FURTADO) e STATUS prenha/vazia.
    NÃO usa mais a aba 'ATUALIZAÇÃO SEMANAL' (aba a ser aposentada). Validado vs
    docx 24/07: prenhas 34 / vazias 28 / total 62 — bate EXATO.
    Colunas ANIMAIS (linha 3 header, dados r4+): 1 ANIMAL, 2 STATUS, 3 LOCAL."""
    src = _latest_no_plantel("*PLANTEL ARRENDAMENTOS E RECEPTORAS.xlsx", "receptoras")
    rep.fontes["receptoras"] = src.name
    # mesma leitura (já reconciliada) que headcount, transferências e confirmados
    # usam — antes cada um abria a aba ANIMAIS por conta própria
    pren = vaz = 0
    for info in _receptoras_info().values():
        if _norm(info.get("local")) not in RECEPTORAS_LOCAIS_ATIVOS:
            continue
        st = _norm(info.get("status"))
        if st.startswith("PRENHA"):
            pren += 1
        elif st.startswith("VAZIA"):
            vaz += 1
    doadoras_plantel = _count_doadoras()             # linhas da aba PLANEJAMENTO
    doadoras = DOADORAS_INDICE or doadoras_plantel
    rep.receptoras = {
        "total": pren + vaz,
        "prenhas": pren,
        "vazias": vaz,
        # Índice = vazias ÷ doadoras (linhas da aba PLANEJAMENTO). Confirmado
        # contra os dois pontos do histórico (21/08: doadoras=12, ciclando=10,
        # índice=2,5 — só 30÷12 fecha; 30÷10 dá 3,0) depois de eu ter "corrigido"
        # isto errado em 28/08/2026 pra usar ciclando, sem checar contra semana
        # nenhuma. Revertido. 'doadoras_ciclando' é indicador PRÓPRIO no relatório
        # (card ao lado), não entra nesta conta.
        "doadoras": doadoras,
        "doadoras_fonte": "fixo" if DOADORAS_INDICE else "planejamento",
        "doadoras_plantel": doadoras_plantel,
        "indice_eficiencia": round(vaz / doadoras, 1) if doadoras else None,
        # preenchido em bases/semanal_manual.json (ver _manual): sem fonte de dado
        "doadoras_ciclando": None,
    }
    if DOADORAS_INDICE and DOADORAS_INDICE != doadoras_plantel:
        print(f"  [receptoras] índice usa {DOADORAS_INDICE} doadoras (fixo); "
              f"PLANEJAMENTO tem {doadoras_plantel}")


# Denominador do índice de eficiência.
# Era FIXO em 10 pela reunião de 2026-07-31, porque nenhuma leitura do plantel dava
# esse número. Em 07/08/2026 o relatório oficial trocou o divisor: 29 vazias com
# índice 2,4 = 29/12, e 12 é exatamente CATEGORIA='DOADORA' no plantel (nas 4 semanas
# anteriores o divisor implícito no docx era 10). Ou seja, o haras passou a usar o
# contado — então paramos de fixar e contamos.
# None = usar as doadoras contadas no plantel. Só voltar a pôr número aqui se o
# haras decidir travar o divisor de novo.
DOADORAS_INDICE = None

# Doadoras novas que ainda não estão na aba PLANEJAMENTO (Arthur, 28/12/2026: 7 -> 9).
# Contam com o mesmo filtro de LOCAL das outras, e cada run avisa. Quando o haras puser
# a linha na PLANEJAMENTO ela passa a contar por lá (casa pelo primeiro nome, não soma
# duas vezes) — aí a entrada sai daqui.
DOADORAS_NA_MAO = ("FARADIBA SAPECADO", "OUSADIA TURVO DA PAO GRANDE")


def _count_doadoras() -> int:
    """Doadoras = linhas da aba PLANEJAMENTO (ESTAÇÃO DE MONTA), não CATEGORIA
    'DOADORA' no plantel.

    Achado em 28/08/2026, pelo próprio haras: 'não devemos puxar as doadoras
    pelo plantel, mas sim pela estação de monta'. Faz sentido — PLANEJAMENTO é
    quem está sendo trabalhada na safra corrente; o plantel é cadastro histórico
    e trazia gente que já vendeu, já saiu ou nunca fez parte deste time (RELIQUIA,
    CANCAO, INUSITADA, BISCA, MEIRELLES, XARDA, XICA apareciam lá e NENHUMA está
    em PLANEJAMENTO). As duas listas não têm quase nada em comum — não é ajuste
    fino, é fonte errada desde o início.

    SÓ AS QUE ESTÃO NO HARAS: a coluna MOVIMENTACOES, criada pelo haras em
    21/09/2026 a pedido do Eduardo, marca quem saiu ('SAIDA-HARAS'). Sem ela o card
    contava as 13 linhas da safra 26/27 inteiras, ADRENALINA e NATUREZA incluídas,
    as duas já no sócio — e o índice de eficiência (vazias/doadoras) dividia por
    13 em vez de 11."""
    master = _latest_estacao_master()
    wb = _load(master)
    ws = wb["PLANEJAMENTO"]
    linhas = list(ws.iter_rows(values_only=True))
    # coluna pelo cabeçalho (linha 3), não por índice fixo: a aba ganha coluna nova
    col_mov = None
    if len(linhas) >= 3:
        for i, nome in enumerate(linhas[2]):
            if _norm(nome).startswith("MOVIMENTA"):
                col_mov = i
                break
    if col_mov is None:
        print("  [doadoras] aba PLANEJAMENTO sem coluna MOVIMENTACOES — contando "
              "todas as linhas, inclusive quem já saiu")
    # O LOCAL do controle de plantel também manda: a MOVIMENTACOES da estação não
    # acompanha a ida pro sócio. Em 04/12/2026 NINA e JAVA (07/11), BELA Q-MARCHA (26/11)
    # e LIBRA (27/11) tinham SAIDA-SOCIO no controle e o card seguia em 11 em vez de 7.
    # Conta quem está na FAZENDA ou no ARRENDAMENTO; doadora que não aparece no roster
    # continua contando, com aviso.
    try:
        local_de = {}
        for l in _plantel_por_status()["linhas"]:
            local_de.setdefault(_norm(_sem_cotista(l.get("nome") or "")), _norm(l.get("local")))
    except Exception as e:
        print(f"  [doadoras] roster indisponível ({e}) — sem filtro de LOCAL")
        local_de = None
    n, fora, sem_roster = 0, [], []
    for i, r in enumerate(linhas, start=1):
        if i < 4 or r[1] is None or not str(r[1]).strip():
            continue
        mov = _norm(r[col_mov]) if col_mov is not None and len(r) > col_mov else ""
        if "SAIDA" in mov:
            fora.append(f"{_s(r[1])} ({_s(r[col_mov])})")
            continue
        if local_de is not None:
            loc = local_de.get(_norm(_sem_cotista(_s(r[1]))))
            if loc is None:
                sem_roster.append(_s(r[1]))
            elif loc != "FAZENDA PAO GRANDE" and not loc.startswith("ARRENDAMENTO"):
                fora.append(f"{_s(r[1])} (LOCAL {loc})")
                continue
        n += 1
    na_planilha = {_norm(_s(r[1])).split(" ")[0] for r in linhas[3:] if r[1]}
    na_mao = []
    for nome in DOADORAS_NA_MAO:
        if _norm(nome).split(" ")[0] in na_planilha:
            continue
        loc = local_de.get(_norm(nome)) if local_de is not None else None
        if loc is not None and loc != "FAZENDA PAO GRANDE" and not loc.startswith("ARRENDAMENTO"):
            fora.append(f"{nome} (LOCAL {loc})")
            continue
        na_mao.append(nome)
        n += 1
    if na_mao:
        print(f"  [doadoras] {len(na_mao)} contada(s) por DOADORAS_NA_MAO, sem linha na "
              f"PLANEJAMENTO: {', '.join(na_mao)}")
    if fora:
        print(f"  [doadoras] {len(fora)} fora da conta: " + "; ".join(fora))
    if sem_roster:
        print(f"  [doadoras] fora do roster, contadas assim mesmo: {', '.join(sem_roster)}")
    wb.close()
    return n


# ------------------------------------------------------------------
# Seção 3 — HEADCOUNT (calculado do roster, espelhando a aba CONTAGEM)
# ------------------------------------------------------------------
# A CONTAGEM é COUNTIF puro sobre o LOCAL do roster:
#     C3 =COUNTIF(PLANTEL!E:E;"FAZENDA PAO GRANDE")      D3 = 25   (digitado)
#     C4 =COUNTIF(PLANTEL!E:E;"ARRENDAMENTO CESAR FURTADO")  D4 = 37   (digitado)
#     C5 =COUNTIF(PLANTEL!E:E;"CENTRAL")                 D5 = 0     (rótulo "CENTRAL")
#     C6 =COUNTIF(PLANTEL!E:E;"SOCIO")                   D6 = 0
# Até 13/11/2026 a linha 5 era o CTE, =COUNTIF(PLANTEL!E:E;"OUTROS"); o haras trocou
# por CENTRAL quando o LOTUS DA CATIMBA foi para a Central do Goretti.
#     E7 =SUM(E3:E6)
# Reproduzimos a MESMA regra (conta linha por LOCAL, sem filtrar STATUS — por isso
# os vendidos pendentes de saída entram) e o MESMO conjunto de buckets. Só muda de
# onde vem o número das receptoras: contado da fonte de receptoras (a mesma da
# seção 2) em vez de digitado na mão. Confere — PAO GRANDE 25 e ARRENDAMENTO CESAR
# FURTADO 37, idênticos ao que estava fixo em D3/D4.
#
# MATO GROSSO fica FORA do headcount por decisão de negócio (confirmado em
# 2026-07-31): os animais de lá não entram na contagem do plantel, e é por isso
# que a CONTAGEM nunca teve linha para eles.
#
# LOCAL vazio não entra (o COUNTIF também ignora), o que descarta de graça a
# pseudo-linha "RECEPTORAS 67" que mora no meio do roster.

# LOCAL no roster -> chave no relatório (rótulo que a CONTAGEM usa)
HEADCOUNT_BUCKETS = {
    "FAZENDA PAO GRANDE": ("FAZENDA", "fazenda_pg"),
    "ARRENDAMENTO CESAR FURTADO": ("ARRENDAMENTO", "arrendamento"),
    # CTE fica para os meses passados que o comitê reconstrói (LEGADO em ago/26).
    # Hoje não há OUTROS com status PLANTEL, então o bucket não aparece.
    "OUTROS": ("CTE", "cte"),
    "CENTRAL": ("CENTRAL", "central"),     # ver STATUS_CENTRAL / _local_do_roster
    "SOCIO": ("SOCIO", "socio"),
}
# LOCAL que existe no roster mas não conta no headcount.
HEADCOUNT_LOCAIS_FORA = ("MATO GROSSO",)
# LOCAL da fonte de receptoras -> LOCAL do roster
RECEPTORAS_PARA_BUCKET = {
    "PAO GRANDE": "FAZENDA PAO GRANDE",
    "ARRENDAMENTO CESAR FURTADO": "ARRENDAMENTO CESAR FURTADO",
}


def _slug_local(local: str) -> str:
    return local.lower().replace(" ", "_")


def _receptoras_por_local(src: Path | None = None) -> dict:
    """{LOCAL do roster: nº de receptoras}. Mesma regra da seção 2 (prenha/vazia)."""
    out = {}
    for info in _receptoras_info(src).values():
        loc = _norm(info.get("local"))
        # Arrendamento de outra época também é arrendamento: o SANTO ONOFRE teve 69–94
        # receptoras de ago/2023 a jan/2024 e ficava fora (o headcount de jan/24 saía
        # 70 em vez de 164). Hoje só existe o Cesar Furtado, então nada muda.
        if loc in RECEPTORAS_LOCAIS_ATIVOS:
            alvo = RECEPTORAS_PARA_BUCKET[loc]
        elif loc.startswith("ARRENDAMENTO"):
            alvo = loc
        else:
            continue
        st = _norm(info.get("status"))
        if st.startswith("PRENHA") or st.startswith("VAZIA"):
            out[alvo] = out.get(alvo, 0) + 1
    return out


# DE TERCEIRO na FAZENDA ou no ARRENDAMENTO conta no headcount: são doadoras de
# terceiros em parceria de embriões, fisicamente aqui. Apurado em 02/09/2026 contra
# as atualizações semanais divulgadas (BABEL e DENGOSA entraram em 08/08/2025 e foram
# devolvidas em 12/02/26, CAMORRA em 30/03/26, BEGONIA em 16/04/26 — a série 4/2/1/0
# bate) e portado em 30/11/2026, quando o Arthur pediu o plantel médio por ano
# "inclusive de terceiros". Em OUTROS/SOCIO (onde estão hoje) não conta, nem embrião
# ou receptora de terceiro — esses moram em outras listas.
LOCAIS_TERCEIRO_CONTA = ("FAZENDA PAO GRANDE", "ARRENDAMENTO CESAR FURTADO")
# Fora, mesmo na fazenda/arrendamento (Arthur, 30/11/2026), olhando jan/2024:
#  - linha DUPLICADA: "HORAH DA PAO GRANDE 2", OBS "CONSTA DUAS VEZES NO PLANTEL -
#    ZERADA 1X" — a HORAH já está no roster. Pela OBS, ou pelo nome com número no fim
#    cujo nome sem o número já foi contado;
#  - quem SAIU: JAGUNCO DA CATIMBA, LOCAL ARRENDAMENTO e OBS "DOADO PARA O MU...". O
#    LOCAL envelhece (MOVIMENTAÇÕES manda nele); doado/devolvido na OBS ou CONDIÇÃO
#    ATUAL = SAIU DO HARAS dizem que o animal não está aqui.
RX_TERCEIRO_DUPLICADO = re.compile(r"DUAS VEZES|DUPLICAD|REPETID")
RX_TERCEIRO_SAIU = re.compile(r"\bDOAD[OA]\b|\bDOACAO\b|DEVOLVID|SAIU DO HARAS")


def terceiros_que_contam(descartadas: list, contados=()) -> list:
    """Linhas DE TERCEIRO que o roster descartou por status e que entram no headcount.
    `contados`: nomes (normalizados) que o roster já conta, pra pegar a duplicada.
    Uma função só para a contagem (headcount_de) e a auditoria (excel_headcount)."""
    contados = set(contados or ())
    out, vistos = [], set()
    for d in descartadas or []:
        if d.get("motivo") != "status fora do plantel" or _norm(d.get("status")) != "DE TERCEIRO":
            continue
        loc = _norm(d.get("local"))
        if ((loc not in LOCAIS_TERCEIRO_CONTA and not loc.startswith("ARRENDAMENTO"))
                or _norm(d.get("categoria")) in CATEGORIAS_FORA_DO_HEADCOUNT):
            continue
        obs = _norm(d.get("obs"))
        if RX_TERCEIRO_DUPLICADO.search(obs):
            continue
        if _norm(d.get("condicao")) == CONDICAO_SAIU or RX_TERCEIRO_SAIU.search(obs):
            continue
        k = _norm(_sem_cotista(d.get("nome") or ""))
        base = re.sub(r"\s+\d+$", "", k)
        if k in vistos or (base != k and (base in contados or base in vistos)):
            continue
        vistos.add(k)
        out.append(d)
    return out


def _bucket_do_local(local: str):
    """(rótulo, chave) do bucket do LOCAL, ou None. Arrendamento de outra época
    (ARRENDAMENTO FAZENDA SANTO ONOFRE, 2022–2023) é o mesmo bucket de hoje."""
    if local in HEADCOUNT_BUCKETS:
        return HEADCOUNT_BUCKETS[local]
    if local.startswith("ARRENDAMENTO"):
        return HEADCOUNT_BUCKETS["ARRENDAMENTO CESAR FURTADO"]
    return None


def headcount_de(plantel_src: Path | None = None,
                 receptoras_src: Path | None = None,
                 quando: date | None = None,
                 receptoras: dict | None = None) -> tuple[dict, list[str]]:
    """Headcount por bucket a partir de UM par de arquivos (roster + receptoras).

    Separado de `build_headcount` porque o comitê precisa do mesmo número para um
    mês PASSADO — e reimplementar a contagem lá seria ter duas versões da regra
    (é a mesma razão pela qual tools/excel_headcount.py chama estas funções em
    vez de refazer os filtros). Sem argumento, é o estado de hoje.

    `receptoras` ({LOCAL: n}) substitui a leitura do arquivo de receptoras: antes de
    set/2023 ele não existia (ver build_headcount_mensal._receptoras_antigas).

    Devolve (headcount, LOCAIS desconhecidos fora da contagem)."""
    # 1) animais por LOCAL, do MESMO roster que o resto do fechamento usa.
    #    Relia a planilha aqui dentro e contava linha a linha sem filtro nenhum —
    #    funcionava porque a planilha semanal já vinha curada. Com o roster mensal
    #    isso contaria vendido, morto, embrião e a linha repetida por cotista.
    animais: dict[str, int] = {}
    roster = _plantel_por_status(plantel_src, quando)
    for linha in roster["linhas"]:
        local = _norm(linha["local"])
        if not local:
            continue
        # OUTROS é o rótulo do CTE e também o destino de quem sai ("MUDOU O LOCAL
        # PARA OUTROS"): ali só conta status PLANTEL. Validado contra as semanais
        # divulgadas em 02/09/2026; sem isso o CTE de ago/26 saía 2 (a potra
        # vendida pendente de saída em OUTROS entrava junto com o cavalo de pista).
        if local == "OUTROS" and _norm(linha.get("status_plantel")) != "PLANTEL":
            continue
        animais[local] = animais.get(local, 0) + 1
    # doadora DE TERCEIRO na fazenda/arrendamento (ver LOCAIS_TERCEIRO_CONTA)
    for d in terceiros_que_contam(roster["descartadas"], {_norm(l["nome"]) for l in roster["linhas"]}):
        local = _norm(d["local"])
        animais[local] = animais.get(local, 0) + 1

    # 2) receptoras: contadas da fonte de receptoras
    if receptoras is None:
        receptoras = _receptoras_por_local(receptoras_src)

    # 3) monta os buckets. LOCAL fora da contagem é ignorado; LOCAL desconhecido
    #    também não entra (a CONTAGEM não o teria), mas vira aviso — assim um
    #    local novo no roster aparece pra alguém decidir, em vez de sumir calado.
    #    Dois LOCAIS podem cair no mesmo bucket (arrendamento antigo): soma.
    detalhe, chaves, fora = {}, {}, {}
    for local in sorted(set(animais) | set(receptoras)):
        a = animais.get(local, 0)
        rc = receptoras.get(local, 0)
        bucket = None if local in HEADCOUNT_LOCAIS_FORA else _bucket_do_local(local)
        if bucket is None:
            fora[local] = a + rc
            continue
        rotulo, chave = bucket
        d = detalhe.setdefault(rotulo, {"animais": 0, "receptoras": 0, "total": 0})
        d["animais"] += a
        d["receptoras"] += rc
        d["total"] += a + rc
        chaves[chave] = chaves.get(chave, 0) + a + rc

    total = sum(v["total"] for v in detalhe.values())
    detalhe["TOTAL GERAL"] = {
        "animais": sum(v["animais"] for k, v in detalhe.items() if k != "TOTAL GERAL"),
        "receptoras": sum(v["receptoras"] for k, v in detalhe.items() if k != "TOTAL GERAL"),
        "total": total,
    }

    # A conferência contra a aba CONTAGEM saiu: aquela aba é um COUNTIF dentro do
    # arquivo de DIVULGAÇÃO, e conferir o cálculo contra o que foi divulgado não
    # confere nada — é o próprio número que se quer auditar. Quem confere o headcount
    # é o relatório oficial, no placar do fechamento.
    desconhecidos = [l for l in fora if l not in HEADCOUNT_LOCAIS_FORA]
    return ({"total": total, **chaves, "detalhe": detalhe, "fora_da_contagem": fora},
            desconhecidos)


def build_headcount(rep: Report):
    rep.headcount, desconhecidos = headcount_de()
    if desconhecidos:
        fora = rep.headcount["fora_da_contagem"]
        print("  [headcount] LOCAL novo no roster, FORA da contagem — conferir:")
        for l in desconhecidos:
            print(f"    - {l}: {fora[l]}")


# ------------------------------------------------------------------
# Seção 5 — SAÍDAS / ENTRADAS / TRANSFERÊNCIAS  (CONTROLE_DE_PLANTEL aba MOVIMENTAÇÕES)
# ------------------------------------------------------------------
def _categorize_mov(obs: str):
    if "MUDOU O LOCAL PARA FAZENDA PAO GRANDE" in obs or "MUDOU O LOCAL PARA ARRENDAMENTO" in obs:
        return "TRANSFERENCIA"
    if "SAIU DO HARAS" in obs:
        return "SAIDA"
    # Doação também é saída física, e não vem escrita como "SAIU DO HARAS".
    if "DOADO" in obs or "DOACAO" in obs:
        return "SAIDA"
    if "CHEGOU NO HARAS" in obs:
        return "ENTRADA"
    return None


# Aba SAIDAS-ENTRADAS do controle mensal (reunião 2026-07-31): fonte oficial de
# saída/entrada. O haras começou a preencher em 12/08/2026.
# Colunas: B animal, C local saída, D local entrada, E data, F classificação.
# Δ combinado: entrada = nascimento + compra; saída = venda + morte.
#
# A classificação vem digitada com o sentido colado no motivo — a primeira linha real
# foi 'SAIDA-SOCIO'. Só as palavras de motivo abaixo não bastavam: 'SAIDA-SOCIO' não
# casava com nada, caía no `else None` e era descartada em silêncio. Como a aba já
# tinha linha, ela vencia como fonte oficial e a saída da semana virava 0 — foi assim
# que LINDEZA DA PAO GRANDE (12/08/2026) sumiu do fechamento de 14/08.
CLASSIF_ENTRADA = ("NASCIMENTO", "COMPRA")
CLASSIF_SAIDA = ("VENDA", "MORTE", "SOCIO")
# SAIDA-SOCIO só fica fora do Δ quando quem sai é RECEPTORA: ela só é contada em
# PAO GRANDE/ARRENDAMENTO, então ir pro sócio a tira de lá mas não mexe no Δ de
# ANIMAIS (é outro total, tratado à parte — ver _refina_afeta_headcount). Era regra
# geral pra qualquer 'SOCIO' e estava errada: em 28/08/2026 a GIM MATIZA (GARANHÃO,
# destino nomeado 'VALTER LIMA') saiu de verdade, física — Δ oficial contou as DUAS
# saídas da semana (-02), não só a venda. Physical is physical: se o bicho deixou a
# fazenda, conta, sócio ou não.
CLASSIF_FORA_DO_DELTA = ("SOCIO",)


def _classificar_se(classif: str, animal: str = ""):
    """(sentido, afeta_headcount) da classificação da aba SAIDAS-ENTRADAS.
    (None, None) = vocabulário desconhecido; quem chama tem de avisar, não engolir."""
    def _sai():
        eh_socio_exempt = (any(c in classif for c in CLASSIF_FORA_DO_DELTA)
                           and _norm(animal).startswith("RECEPTORA"))
        return "SAIDA", not eh_socio_exempt
    if classif.startswith("ENTRADA"):
        return "ENTRADA", True
    if classif.startswith("SAIDA"):
        return _sai()
    if any(c in classif for c in CLASSIF_ENTRADA):
        return "ENTRADA", True
    if any(c in classif for c in CLASSIF_SAIDA):
        return _sai()
    return None, None


def _txt(v) -> str | None:
    """Texto livre da aba SAIDAS-ENTRADAS como vai para o painel: maiúsculas e
    espaços colapsados, acentos preservados. A coluna de destino é digitada à mão e
    chegou 'PEDRO ANTonio' na linha da PEDRITA em 25/09/2026, destoando de todas as
    outras. A planilha é do haras e não se corrige lá — normaliza aqui, na leitura."""
    t = _s(v)
    return " ".join(t.split()).upper() if t else t


# animal -> lançamento da aba SAIDAS-ENTRADAS, SEM filtro de janela. O fallback do
# roster consulta aqui antes de dar a saída como sem data (ver _saidas_por_mudanca_de_local).
_LANCAMENTOS_SAIDA: dict = {}
# ENTRADA da aba com data nas 4 semanas antes da janela (ver _entradas_lancadas_depois)
_ENTRADAS_ANTES: list = []


def _saidas_entradas_planilha(wb, ini: date, fim: date):
    """Lê a aba SAIDAS-ENTRADAS. Devolve None se ela não existir ou estiver vazia,
    pra que o cálculo caia na diferença de roster (comportamento atual)."""
    if "SAIDAS-ENTRADAS" not in wb.sheetnames:
        return None
    evs = {"SAIDA": [], "ENTRADA": []}
    achou = False
    desconhecidas = []
    _LANCAMENTOS_SAIDA.clear()
    _ENTRADAS_ANTES.clear()
    for i, r in enumerate(wb["SAIDAS-ENTRADAS"].iter_rows(values_only=True), start=1):
        if i < 3 or r[1] is None or not str(r[1]).strip():
            continue
        achou = True
        d = _dt(r[4])
        # TODO lançamento vai para o mapa, com janela ou sem ela: é onde o fallback
        # do roster busca a data de quem saiu antes da semana em que o LOCAL mudou.
        # A GABRIELA ELFAR está lançada em 17/08/2026 (PAO GRANDE -> HARAS RESSACA) e
        # só mudou de LOCAL agora — pelo corte de janela a linha existia e a saída
        # aparecia sem data nenhuma no painel.
        _LANCAMENTOS_SAIDA[_norm(r[1])] = {
            "data": d.isoformat() if d else None, "classificacao": _s(r[5]),
            "local_saida": _txt(r[2]), "local_entrada": _txt(r[3])}
        # entrada de antes da janela: candidata a lançamento atrasado (ver
        # _entradas_lancadas_depois)
        if d and ini - timedelta(days=28) <= d < ini:
            alvo, afeta = _classificar_se(_norm(r[5]), _s(r[1]))
            if alvo == "ENTRADA":
                _ENTRADAS_ANTES.append({
                    "animal": _s(r[1]), "data": d.isoformat(),
                    "classificacao": _s(r[5]), "afeta_headcount": afeta,
                    "local_saida": _txt(r[2]), "local_entrada": _txt(r[3])})
        if not d or not (ini <= d <= fim):
            continue
        classif = _norm(r[5])
        alvo, afeta = _classificar_se(classif, _s(r[1]))
        if alvo is None:
            # classificação nova na planilha: avisar, nunca virar zero calado
            desconhecidas.append(f"linha {i} ({_s(r[1])}): {_s(r[5])!r}")
            continue
        evs[alvo].append({"animal": _s(r[1]), "data": d.isoformat(),
                          "classificacao": _s(r[5]), "afeta_headcount": afeta,
                          "local_saida": _txt(r[2]), "local_entrada": _txt(r[3])})
    if desconhecidas:
        print(f"  [SAIDAS-ENTRADAS] classificação não reconhecida em "
              f"{len(desconhecidas)} linha(s) da janela — NÃO entraram na conta: "
              + "; ".join(desconhecidas))
    return evs if achou else None


# TRANSFERÊNCIA INTERNA = animal que trocou de LOCAL entre os dois locais próprios
# (FPG <-> arrendamento) na aba ANIMAIS do PLANTEL ARRENDAMENTOS E RECEPTORAS.
# A aba MOVIMENTAÇÕES do controle mensal NÃO serve: a última transferência lançada
# lá é de setembro/2025. Em 07/08/2026 o relatório oficial disse 14 transferências e
# o diff de LOCAL dá exatamente 14 (5 arrendamento->FPG, 9 FPG->arrendamento).
# Igual a saídas/entradas, é diff: precisa do mapa da semana anterior. Sem ele
# (primeira captura), fica em branco — nunca zero.
def _receptoras_arquivos() -> list:
    """Arquivos de receptoras, do mais recente pro mais antigo (por mtime)."""
    cands = [f for d in _estacao_dirs()
             for f in d.glob("*PLANTEL ARRENDAMENTOS E RECEPTORAS.xlsx")
             if not f.name.startswith("~$")]
    return sorted(cands, key=lambda f: f.stat().st_mtime, reverse=True)


def _receptoras_info(src: Path | None = None) -> dict:
    """{ANIMAL: {local, status, embriao, obs}} da aba ANIMAIS — TODAS as linhas,
    inclusive fora dos nossos locais, pra saber pra onde o animal foi.

    Sem `src`, durante um fechamento: o arquivo MAIS RECENTE, com a semana anterior
    de fallback para linha que sumiu (ver _reversoes_receptoras). Com `src` explícito — o comitê de
    um mês passado, o bootstrap de transferências —, o arquivo cru."""
    if src is None:
        src = _latest_no_plantel("*PLANTEL ARRENDAMENTOS E RECEPTORAS.xlsx", "receptoras")
        if _SEMANA_EM_CURSO:
            chave = (str(src), src.stat().st_mtime, _SEMANA_EM_CURSO)
            if _RECEP_MEMO.get("chave") != chave:
                cru = _receptoras_cru(src)
                cru.update(_reversoes_receptoras(cru, src.name, _SEMANA_EM_CURSO))
                _RECEP_MEMO.update(chave=chave, dado=cru)
            return {k: dict(v) for k, v in _RECEP_MEMO["dado"].items()}
    return _receptoras_cru(src)


# semana sendo fechada — posta por build_report; fora de um fechamento fica None
_SEMANA_EM_CURSO: str | None = None
_RECEP_MEMO: dict = {}
# (animal, campo) que VOLTOU a um valor antigo na troca de arquivo desta semana —
# vale como estado, mas não é movimento da semana (ver _reversoes_receptoras)
_RECEP_REVERSOES: set = set()
# 'RECEP 01', 'RECEP 01 (2)': nome de receptora comprada antes de ganhar número
RX_RECEP_PROVISORIA = re.compile(r"RECEP\s*\d+\b")


def _reversoes_receptoras(cru: dict, fonte: str, semana: str) -> dict:
    """Arquivo MAIS RECENTE manda no estado; a semana anterior é FALLBACK.

    Em 02/10/2026 o haras trocou o 'EDITAR OUTUBRO' por um 'EDITAR NOVEMBRO'. Seis
    campos voltaram ao valor de antes de 18/09 — A220, 55, 519 e 07 ALAZÃ de novo em
    Pao Grande, 440 e 453 de novo PRENHA. O relatório do haras confirma o arquivo
    novo como estado (Fazenda 93, Arrendamento 35, vazias 22) mas NÃO lista as 4 como
    transferência da semana: a troca de arquivo acertou cadastro, não moveu animal.

    Por isso, na semana em que o arquivo-fonte troca de nome:
      - o ESTADO é o do arquivo novo (headcount, prenhas/vazias) — nada é segurado;
      - campo que volta a um valor que a receptora já tinha ANTES da última mudança
        não vira EVENTO da semana: nem transferência, nem prenhez nova no fallback
        de confirmados. Sai aviso nominal;
      - receptora que SUMIU do arquivo novo cai no fallback: fica a linha da semana
        anterior, com aviso — falta de dado não é saída.
    Na semana seguinte o "anterior" já é este estado, então nada fica preso.
    Fora de troca de arquivo, toda mudança é edição deliberada e conta.

    'Anterior' é o arquivo de linhas que NÓS arquivamos, não o arquivo do Drive: o
    'EDITAR OUTUBRO' foi apagado, e na Azure ele nem existe.

    Devolve as linhas da semana anterior que sumiram do arquivo novo; as reversões
    vão para _RECEP_REVERSOES."""
    _RECEP_REVERSOES.clear()
    ant = _arquivo_anterior(semana)
    prev = {_norm(l.get("animal")): l for l in (ant.get("receptoras") or [])}
    fonte_ant = (ant.get("fontes") or {}).get("receptoras")
    if not prev or fonte_ant in (None, fonte):
        return {}
    prev_wid = ant.get("semana") or max(
        (f.stem for f in FONTES_DIR.glob("*.json") if f.stem < semana), default="")
    historico = {}
    for f in sorted(FONTES_DIR.glob("*.json")):
        if f.stem >= prev_wid:
            continue
        for l in _linhas_da_semana(f.stem).get("receptoras") or []:
            a = _norm(l.get("animal"))
            for campo in ("local", "status"):
                historico.setdefault((a, campo), set()).add(_norm(l.get(campo)))
    voltas = []
    for animal, info in cru.items():
        p = prev.get(animal)
        if not p:
            continue
        for campo in ("local", "status"):
            novo, antes = info.get(campo), p.get(campo)
            if _norm(novo) != _norm(antes) and _norm(novo) in historico.get((animal, campo), set()):
                _RECEP_REVERSOES.add((animal, campo))
                voltas.append((animal, campo, antes, novo))
    # Nome PROVISÓRIO de receptora comprada ('RECEP 01', em isolamento) some quando
    # ela ganha número — não é falta de dado. Em 04/12/2026 RECEP 01–03 viraram
    # 553–555 no arrendamento e o fallback as manteve na Pao Grande: Fazenda 81 em
    # vez de 78, as 3 contadas duas vezes.
    provisorias = [a for a in prev if a not in cru and RX_RECEP_PROVISORIA.match(a)]
    sumiram = {a: {k: prev[a].get(k) for k in ("local", "status", "embriao", "obs")}
               for a in prev if a not in cru and a not in provisorias}
    print(f"  [receptoras] arquivo trocou ({fonte_ant} -> {fonte}).")
    if provisorias:
        print(f"  [receptoras] {len(provisorias)} nome(s) provisório(s) saíram do arquivo "
              f"novo (ganharam número) — não ficam da semana passada: {', '.join(provisorias)}")
    if voltas:
        print(f"  [receptoras] {len(voltas)} campo(s) voltaram a um valor anterior à última "
              f"mudança — valem como estado, mas NÃO contam como movimento da semana:")
        for a, c, antes, novo in voltas:
            print(f"    - {a} {c}: {antes!r} -> {novo!r}")
    if sumiram:
        print(f"  [receptoras] {len(sumiram)} receptora(s) sumiram do arquivo novo — "
              f"mantidas como na semana passada: " + ", ".join(sumiram))
    return sumiram


def _receptoras_cru(src: Path) -> dict:
    wb = _load(src)
    # Até out/2025 a aba se chamava RECEPTORAS, com o mesmo layout (ANIMAL, STATUS,
    # LOCAL, EMBRIÃO, OBSERVAÇÃO a partir da coluna B, cabeçalho na linha 3). Sem o
    # fallback, o headcount de um mês de 2024/25 morria em "Worksheet ANIMAIS does
    # not exist".
    ws = wb["ANIMAIS"] if "ANIMAIS" in wb.sheetnames else wb["RECEPTORAS"]
    out, repetidos = {}, []
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        if i < 4 or r[1] is None:
            continue
        # Cada LINHA é um animal. Receptora recém-comprada entra com nome provisório,
        # e dois lotes podem repetir o nome: no arquivo de nov/2026 (contagem física
        # do haras em 02/12) RECEP 01–03 são as 3 compradas em 26/11 e o lote RECEP
        # 01–12 vem logo abaixo. Chaveado só pelo nome, a segunda linha apagava a
        # primeira e o arrendamento perdia 3 receptoras. A repetida ganha " (2)".
        nome = _norm(r[1])
        k, n = nome, 2
        while k in out:
            k, n = f"{nome} ({n})", n + 1
        if k != nome:
            repetidos.append(k)
        # "PENHA POTRO AO PÉ" (956, nov/2026) é PRENHA digitado errado: sem isto a
        # receptora não entra em prenha nem em vazia e some da contagem.
        st = _s(r[2])
        if st and re.match(r"(?i)\s*PENHA\b", st):
            st = re.sub(r"(?i)^\s*PENHA", "PRENHA", st)
        out[k] = {"local": _norm(r[3]), "status": st,
                  "embriao": _s(r[4]), "obs": _s(r[5])}
    wb.close()
    if repetidos:
        print(f"  [receptoras] {src.name}: nome repetido na aba, contado como animal "
              f"separado: {', '.join(repetidos)}")
    return out


def _receptoras_locais(src: Path | None = None) -> dict:
    """{ANIMAL: LOCAL} da aba ANIMAIS, só quem está num local nosso."""
    return {k: v["local"] for k, v in _receptoras_info(src).items()
            if v["local"] in RECEPTORAS_LOCAIS_ATIVOS}


def _transferencias_internas(rep: Report) -> list | None:
    """Diff do LOCAL vs o mapa da semana anterior. None = sem base de comparação."""
    hist = _load_hist()
    prev = None
    for wid in sorted(hist):
        if wid < rep.semana_atual and hist[wid].get("receptoras_locais"):
            prev = hist[wid]["receptoras_locais"]
    cur = rep.receptoras_locais or {}
    if not cur:
        return None
    if not prev:
        # Bootstrap: nenhuma semana anterior guardou o mapa (o campo é novo). Cai no
        # arquivo de receptoras anterior, que é o retrato de onde os animais estavam.
        anteriores = _receptoras_arquivos()[1:]
        if not anteriores:
            print("  [transferências] sem mapa de LOCAL da semana anterior e sem "
                  "arquivo anterior de receptoras — fica EM BRANCO, não zero")
            return None
        prev = _receptoras_locais(anteriores[0])
        print(f"  [transferências] primeira semana com mapa de LOCAL: comparando com "
              f"{anteriores[0].name} (da próxima em diante, compara com o snapshot)")
    transf = _saltos_internos(rep, prev, cur)
    transf += _transferencias_de_animais(rep)
    return transf


LOCAIS_SEMANA = BASE_DIR / "_cache" / "locais_semana.json"
# só Fazenda <-> Arrendamento é transferência interna (nomes da planilha de receptoras)
_LOCAIS_INTERNOS_RECEP = ("PAO GRANDE", "ARRENDAMENTO CESAR FURTADO")


def _saltos_internos(rep: Report, prev: dict, cur: dict) -> list:
    """Transferências internas de receptora pelo TRAJETO da semana, não só pelas
    pontas.

    Comparar a foto da semana passada com a de agora perde escala: em 02/10/2026 a
    532 foi do Arrendamento para a Fazenda (o haras listou entre as 15) e, no mesmo
    dia, da Fazenda para o sócio. Ponta a ponta ficava Arrendamento -> Sócio, que não
    é transferência interna, e o card caiu para 14. A planilha não guarda histórico;
    o que guarda são as nossas rodadas. Cada rodada da semana registra onde cada
    receptora estava (LOCAIS_SEMANA, vai no estado do bucket), e a transferência é
    cada salto Fazenda <-> Arrendamento ao longo dessa sequência.

    Volta de cadastro na troca de arquivo (_RECEP_REVERSOES) continua não contando."""
    obs = {}
    if LOCAIS_SEMANA.exists():
        try:
            obs = json.loads(LOCAIS_SEMANA.read_text(encoding="utf-8"))
        except Exception:
            obs = {}
    semana = obs.get(rep.semana_atual) or []
    if not semana or semana[-1].get("locais") != cur:
        semana = semana + [{"quando": datetime.now().isoformat(timespec="minutes"),
                            "locais": dict(cur)}]
    # guarda só as semanas recentes: a sequência só serve para a semana em curso
    obs = {w: v for w, v in obs.items() if w >= rep.semana_inicio} | {rep.semana_atual: semana}
    _grava_estado(LOCAIS_SEMANA, obs)

    trajeto = [prev] + [o.get("locais") or {} for o in semana]
    out, escalas, idas_e_voltas = [], [], []
    for animal in sorted(set().union(*trajeto)):
        passos = [t.get(animal) for t in trajeto]
        saltos = []
        for i in range(len(passos) - 1):
            a, b = passos[i], passos[i + 1]
            if not a or not b or a == b:
                continue
            if a not in _LOCAIS_INTERNOS_RECEP or b not in _LOCAIS_INTERNOS_RECEP:
                continue
            if (animal, "local") in _RECEP_REVERSOES and b == cur.get(animal):
                continue
            # Ida e volta na mesma semana se anula (Arthur, 04/12/2026): é edição
            # desfeita entre duas rodadas, não movimento. Naquele dia a 526 foi pro
            # Arrendamento e voltou na planilha em uma hora, e RECEP 01–03 (que nem
            # existiam mais) apareciam indo e voltando — 9 transferências, 1 real.
            if saltos and saltos[-1] == (b, a):
                saltos.pop()
                idas_e_voltas.append(f"{animal} ({a} <-> {b})")
                continue
            saltos.append((a, b))
        for a, b in saltos:
            out.append({"animal": animal, "tipo": "RECEPTORA",
                        "local_saida": a, "local_entrada": b})
            if b != cur.get(animal):
                escalas.append(f"{animal}: {a} -> {b} -> {cur.get(animal) or 'fora (sócio/outro)'}")
    if escalas:
        print(f"  [transferências] {len(escalas)} receptora(s) mudaram mais de uma vez na "
              f"semana — a escala conta: " + "; ".join(escalas))
    if idas_e_voltas:
        print(f"  [transferências] ida e volta na mesma semana, fora da conta: "
              + "; ".join(idas_e_voltas))
    return out


# Transferência interna é FPG <-> ARRENDAMENTO, nos dois sentidos (regra do Arthur,
# 10/09/2026). Qualquer outra troca de LOCAL é entrada, saída ou mudança de bucket,
# não transferência.
LOCAIS_INTERNOS = ("FAZENDA PAO GRANDE", "ARRENDAMENTO CESAR FURTADO")


def _transferencias_de_animais(rep: Report) -> list:
    """Animal do plantel que mudou de LOCAL entre a semana passada e esta.

    O detector olhava só o mapa de RECEPTORAS, então transferência de animal
    passava batido: em 10/09/2026 o LEGADO DA PAO GRANDE saiu de FAZENDA PAO
    GRANDE para ARRENDAMENTO CESAR FURTADO, o haras publicou "Transferências
    internas: 01" e o nosso card ficou 0 — o Arrendamento até subia para 44, sem
    nada explicando de onde vinha.

    A comparação sai do arquivo de linhas arquivado (ver _arquivo_anterior), que
    guarda o LOCAL de cada animal do roster — é exatamente para isto que ele
    existe."""
    ant = {_norm(x.get("nome")): _norm(x.get("local"))
           for x in (_arquivo_anterior(rep.semana_atual).get("roster") or [])}
    if not ant:
        return []
    # as linhas do roster ainda nao estao em _LINHAS_BRUTAS aqui — este passo roda
    # antes do build do headcount —, entao le direto (o workbook ja esta em cache)
    linhas = _LINHAS_BRUTAS.get("roster") or _plantel_por_status()["linhas"]
    out = []
    for l in linhas:
        k, agora = _norm(l.get("nome")), _norm(l.get("local"))
        antes = ant.get(k)
        if not antes or antes == agora:
            continue
        if antes in LOCAIS_INTERNOS and agora in LOCAIS_INTERNOS:
            out.append({"animal": l.get("nome"), "tipo": _s(l.get("categoria")),
                        "local_saida": antes, "local_entrada": agora})
    if out:
        print(f"  [transferências] {len(out)} animal(is) mudaram de LOCAL entre "
              f"Fazenda e Arrendamento: "
              + "; ".join(f"{x['animal']} ({x['local_saida']} -> {x['local_entrada']})"
                          for x in out))
    return out


def build_movimentacao(rep: Report, ini: date, fim: date):
    src = _latest_no_plantel("*CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx", "controle mensal")
    rep.fontes["controle_plantel_mensal"] = src.name
    wb = _load(src)
    rep.saidas_planilha = _saidas_entradas_planilha(wb, ini, fim)
    ws = wb["MOVIMENTAÇÕES"]
    evs = {"SAIDA": [], "ENTRADA": [], "TRANSFERENCIA": []}
    ultimo = None  # último lançamento DATADO da aba, de qualquer tipo
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        if i < 3 or r[3] is None:
            continue
        d = _dt(r[3])
        if not d:
            continue
        if ultimo is None or d > ultimo:
            ultimo = d
        tipo = _categorize_mov(str(r[4] or "").upper())
        if tipo is None:
            continue
        evs[tipo].append({"animal": _s(r[2]), "data": d.isoformat(), "ocorrencia": _s(r[4])})
    inw = lambda x: ini <= date.fromisoformat(x["data"]) <= fim
    # A aba só mede a semana se ela chegou na semana. Parada antes da janela, contar
    # zero afirmaria "não houve movimentação" quando o que existe é falta de
    # lançamento — foi o que fez transferências virar 0 com 14 no relatório oficial.
    rep.saidas = {
        "saidas_semana": sum(1 for x in evs["SAIDA"] if inw(x)),
        "entradas_semana": sum(1 for x in evs["ENTRADA"] if inw(x)),
    }
    # transferências não vêm daqui (ver comentário acima de _receptoras_locais)
    rep.receptoras_locais = _receptoras_locais()
    transf = _transferencias_internas(rep)
    rep.saidas["transferencias_semana"] = len(transf) if transf is not None else None
    rep.detalhe["transferencias_internas"] = transf
    rep.saidas["movimentacao_ultimo_lancamento"] = ultimo.isoformat() if ultimo else None
    if ultimo is None or ultimo < ini:
        rep.saidas["movimentacao_defasada"] = True
        print(f"  [movimentação] {src.name}: último lançamento datado é "
              f"{ultimo.strftime('%d/%m/%Y') if ultimo else 'nenhum'}, antes da janela "
              f"({ini.strftime('%d/%m')}) — a aba MOVIMENTAÇÕES não mede esta semana")
    # listas COMPLETAS datadas p/ filtro client-side
    rep.eventos["saidas"] = evs["SAIDA"]
    rep.eventos["entradas"] = evs["ENTRADA"]
    rep.eventos["transferencias"] = evs["TRANSFERENCIA"]
    wb.close()


# ------------------------------------------------------------------
# Seção 4b — PENDENTES DE SAÍDA / TERCEIROS  (CONTROLE PLANTEL aba PLANTEL)
# ------------------------------------------------------------------
# Reunião com o haras (2026-07-31): vendidos pendentes e terceiros passam a sair do
# roster, pela coluna STATUS PLANTEL.
#
# O haras CUMPRIU — só que no CONTROLE_DE_PLANTEL_PAO_GRANDE mensal (pasta PLANTEL),
# não na cópia semanal. Vocabulário de STATUS PLANTEL em 14/08/2026:
#   semanal (CONTROLE PLANTEL.xlsx) : PLANTEL 143, VENDIDO 6
#   mensal  (CONTROLE_DE_PLANTEL...) : PLANTEL 224, VENDIDO E ENTREGUE 108, OBITO 26,
#                                      DOADO 16, DE TERCEIRO 8, VENDIDO PENDENTE SAIDA 6,
#                                      VENDIDO 3
# Lendo o arquivo errado, os dois indicadores morriam em silêncio: vendidos caía no
# 'Animais para sair', congelado em 24/07 (2 em vez de 6, faltando PATRIMONIO, PODIO e
# PAETE) e terceiros saía 2 em vez de 8. O relatório oficial de 14/08 traz 08 terceiros
# e 06 animais vendidos pendentes — os números do MENSAL.
STATUS_VENDIDO_PENDENTE = "VENDIDO PENDENTE"      # rótulo, para mensagem
# Casar por SUBSTRING exata deixava de fora a grafia errada: em 10/09/2026 o
# PROSPERO DA PAO GRANDE estava como 'VENDIDO PENDENDE DE SAIDA' (typo) e ficava
# fora da lista de vendidos pendentes, mesmo já contando no headcount pelo
# prefixo. Mesma tolerância nos dois lugares — ver PREFIXO_VENDIDO_PENDENTE.
def _e_vendido_pendente(status_plantel, local=None) -> bool:
    """Venda fechada e o animal ainda não entregue ao comprador.

    NÃO filtra por LOCAL, ao contrário da sociedade pendente: para a VENDA o destino
    é o comprador, e estar em SOCIO não quer dizer entregue — a MELISSA DA PAO GRANDE
    está lá e o haras a conta entre os 05 animais. Para a SOCIEDADE é o oposto: ir
    para SOCIO É a saída (ver a marca de OBS em _status_plantel_mensal).

    `local` fica no parâmetro porque quem chama já o tem em mãos e a assimetria acima
    é fácil de esquecer — documentada aqui em vez de virar filtro escondido.

    Exceção: LOCAL OUTROS é o destino de quem sai. Em 13/11/2026 a LEVADA DA PAO
    GRANDE saiu (SAIDA-VENDA na aba), o haras mudou o LOCAL para OUTROS e deixou o
    STATUS em VENDIDO PENDENTE SAIDA; contada como pendente, a saída dela sumia."""
    return (PREFIXO_VENDIDO_PENDENTE in _norm(status_plantel)
            and _norm(local) != "OUTROS")

STATUS_TERCEIRO = "TERCEIRO"
# Sociedade pendente de animal: até 28/08/2026 não tinha marca nenhuma (comentário
# antigo em build_pendentes: "sociedade nunca recebe marca"), então soc_animais
# ficava sempre vazio. O haras passou a marcar na coluna OBS (Y, índice 24) — mesma
# ideia do STATUS_VENDIDO_PENDENTE, coluna diferente.
STATUS_SOCIEDADE_PENDENTE = "EM SOCIEDADE PENDENTE DE SAIDA"
COL_MENSAL_OBS = 24

# Venda com contrato ainda sem assinatura. A regra do haras é não dar baixa sem
# contrato assinado; no V Leilão PG (06/11/2026) a Aline pediu que as vendas entrassem
# na atualização porque o Eduardo quer vê-las. A baixa foi feita e a pendência sai na
# OBS da linha do animal — sem ela, quem lê a atualização toma a venda por fechada.
#
# Duas portas: a lista abaixo (o haras deu a baixa sem escrever nada na planilha) e a
# OBS da própria linha (coluna Y), se o haras passar a escrever lá. Contrato assinado
# SAI DA LISTA.
#
# CONTRATOS_PENDENTES é a lista que o haras mandou em 13/11/2026 (V Leilão PG) e vira
# a lista "Contratos pendentes de assinatura" da seção 5 — inclusive de quem não
# aparece em lista de venda nenhuma (ORIANA segue PLANTEL, o embrião da JAVA não está
# marcado vendido, a OPALA já foi entregue). Nome do cliente fica fora: repo público.
# Atualizada em 19/11/2026: lotes 05 (JAVA, embrião) e 15 (LEVADA) assinados.
# Zerada em 27/11/2026 a pedido do Arthur (saíram 17 OMEGA, 18 ORIANA, 22 PITAYA e
# 24 OPALA). Lista vazia = a tabela some do painel e a OBS das linhas também.
# (lote, animal, categoria, pendência)
CONTRATOS_PENDENTES = []
# OBS na linha do animal. Embrião fica fora: o nome dele é o da doadora, e a JAVA
# doadora ganharia a pendência do embrião.
CONTRATO_NAO_ASSINADO = {nome: pend for _, nome, cat, pend in CONTRATOS_PENDENTES
                         if cat != "EMBRIÃO"}
OBS_CONTRATO_PENDENTE = "Contrato não assinado"
# `_norm` não tira acento, daí o N[AÃ]O.
RE_CONTRATO_PENDENTE = re.compile(
    r"CONTRATO\s+(AINDA\s+)?(N[AÃ]O|SEM)\s+ASSINA"
    r"|SEM\s+ASSINATURA|FALTA\w*\s+(A\s+)?ASSINATURA"
    r"|AGUARDANDO\s+(A\s+)?ASSINATURA|ASSINATURA\s+PENDENTE|PENDENTE\s+DE\s+ASSINATURA")


def _contrato_pendente(nome, obs=None) -> str | None:
    """Pendência do contrato para a OBS da linha, ou None."""
    pend = CONTRATO_NAO_ASSINADO.get(_norm(_sem_cotista(nome)))
    if pend:
        return f"Contrato pendente: {pend}"
    if RE_CONTRATO_PENDENTE.search(_norm(obs)):
        return OBS_CONTRATO_PENDENTE
    return None

# Status que significam "o animal AINDA ESTÁ AQUI".
#
# Vendido conta: a venda foi fechada mas o animal não saiu da fazenda, e enquanto
# não sai ele é headcount. O que tira da conta é a ENTREGA — por isso 'VENDIDO E
# ENTREGUE' fica de fora, junto de OBITO e DE TERCEIRO.
#
# DOADO NÃO conta. Em 04/09/2026 eu tinha incluído (o 61 de sócios divulgado
# batia com 53 PLANTEL + 8 DOADO), e estava errado: os 8 doados de 31/08/2026
# estavam nos sócios e o Eduardo pediu para serem RETIRADOS do plantel — a
# doação é a formalização dessa saída. A lista que o haras mantém para a
# atualização semanal também não os tem. Com eles fora, a contagem vai para 184,
# que é o número daquela lista.
#
# A comparação é EXATA, não por substring: 'VENDIDO' como pedaço de texto casaria
# com 'VENDIDO E ENTREGUE' e traria de volta justamente quem já foi embora.
# 'VENDIDO PENDENTE ...' é venda fechada com animal AINDA AQUI, e a planilha
# escreve isso de três formas: 'VENDIDO PENDENTE SAIDA', 'VENDIDO PENDENTE DE
# SAIDA' e 'VENDIDO PENDENDE DE SAIDA' (typo). A lista exata só tinha a primeira,
# e em 10/09/2026 isso tirou MELISSA, MUSICA e PROSPERO do headcount de uma vez —
# 3 animais que não saíram do lugar, só mudaram de status. Prefixo resolve as três
# e não pega 'VENDIDO E ENTREGUE', que é quem de fato foi embora.
# CENTRAL: animal do plantel que está numa central de reprodução fora da fazenda. Em
# 13/11/2026 o LOTUS DA CATIMBA foi para a Central do Goretti e o controle mensal
# escreveu 'CENTRAL' no STATUS PLANTEL (o LOCAL ficou FAZENDA PAO GRANDE), enquanto a
# planilha da divulgação pôs no LOCAL. Fora desta lista ele sumia do roster e saía
# publicado como saída. O bucket vem de _local_do_roster.
STATUS_CENTRAL = "CENTRAL"
STATUS_NO_PLANTEL = ("PLANTEL", "VENDIDO", "VENDIDO PENDENTE SAIDA", STATUS_CENTRAL)
PREFIXO_VENDIDO_PENDENTE = "VENDIDO PENDEN"
# SOCIEDADE PENDENTE também é animal AINDA AQUI. Até 30/10/2026 a marca vivia só na
# OBS (STATUS_SOCIEDADE_PENDENTE); em 06/11/2026 o haras passou a escrevê-la no
# STATUS PLANTEL ('SOCIEDADE PENDENTE SAIDA', PRIMAVERA DA PAO GRANDE) e o roster a
# descartou: saiu publicada como saída e o headcount caiu 1, com ela na fazenda.
PREFIXO_SOCIEDADE_PENDENTE = "SOCIEDADE PENDEN"


def _status_conta(status) -> bool:
    st = _norm(status)
    return (st in STATUS_NO_PLANTEL or st.startswith(PREFIXO_VENDIDO_PENDENTE)
            or PREFIXO_SOCIEDADE_PENDENTE in st)


def _local_do_roster(local, status) -> str | None:
    """LOCAL que vale para o headcount. 'CENTRAL' no STATUS ou no LOCAL dá o bucket
    CENTRAL: o haras já escreveu nas duas colunas (ver STATUS_CENTRAL)."""
    if _norm(status) == STATUS_CENTRAL or _norm(local) == STATUS_CENTRAL:
        return STATUS_CENTRAL
    return _s(local)
# MARRETADA, autorizada pelo Arthur em 04/09/2026: animal que saiu do plantel e
# cuja linha no controle mensal ainda não foi atualizada. A lista que o haras usa
# na atualização semanal já não o tem. Cada fechamento imprime um aviso, e a
# entrada sai daqui no dia em que a origem for corrigida — override permanente
# esconde erro de cadastro em vez de resolver.
# Cada entrada guarda A PARTIR DE QUANDO vale. O fechamento semanal é o estado de
# HOJE e usa todas, sempre — é o comportamento de sempre e não muda. A data existe
# para quem reconstrói um mês PASSADO (o comitê): uma saída de 04/09/2026 não pode
# apagar animal do fechamento de junho, onde a linha estava certa.
FORA_NA_MAO = {
    "MINEIRO DA PAO GRANDE": (
        date(2026, 9, 4),
        "saiu do plantel (Ana, 04/09/2026); linha ainda diz PLANTEL / ARRENDAMENTO"),
}


def _overrides_validos(quando: date | None = None) -> dict:
    """{NOME: motivo}. `quando=None` (padrão) = todos, que é o que o semanal quer."""
    return {_norm(k): motivo for k, (desde, motivo) in FORA_NA_MAO.items()
            if quando is None or quando >= desde}
# Categoria que não é animal do headcount: embrião não nasceu; receptora é contada
# pela planilha de receptoras, e somar aqui duplicaria.
CATEGORIAS_FORA_DO_HEADCOUNT = ("EMBRIAO", "RECEPTORA")
# Colunas do mensal usadas só aqui. COTAS (%) é a fatia que a PG ainda tem; CONDICAO
# ATUAL registra a movimentação física do animal.
COL_MENSAL_COTAS = 16
COL_MENSAL_CONDICAO = 18
CONDICAO_SAIU = "SAIU DO HARAS"
# LOCAL que significa "está aqui". 'OUTROS' fica de fora de propósito: apesar de a
# CONTAGEM usar esse rótulo para o Centro de Treinamento, na prática ele é o destino
# de quem sai ("MUDOU O LOCAL PARA OUTROS" na aba MOVIMENTAÇÕES). Se o haras confirmar
# que OUTROS é só o CTE, é aqui que se acrescenta.
LOCAIS_NA_PROPRIEDADE = ("FAZENDA PAO GRANDE", "ARRENDAMENTO CESAR FURTADO")
# Layout da aba PLANTEL nos dois arquivos (0-based). O mensal é o mesmo roster com 3
# colunas a mais na frente e cabeçalho 3 linhas abaixo — por isso não dá pra apontar
# o mesmo leitor pros dois sem parametrizar.
PLANTEL_LAYOUT_SEMANAL = {"linha1": 2, "nome": 0, "categoria": 2, "status": 3, "local": 4}
PLANTEL_LAYOUT_MENSAL = {"linha1": 5, "nome": 3, "categoria": 5, "status": 6, "local": 7}


ROSTER_FONTE = "controle_mensal"      # gravado no snapshot; ver _conferir_delta


# "ainda está aqui" para o embrião = onde a receptora dele está. LOCAL SOCIO ou
# COMPRADOR significa que já saiu.
LOCAIS_RECEPTORA_NA_PG = ("PAO GRANDE", "ARRENDAMENTO CESAR FURTADO")


# Embrião de sociedade: 100% do sócio. Na aba ESTAÇÃO isso é COTAS EMBRIÃO vazia
# (ou zero) com SÓCIO EMBRIÃO = 1. Cota parcial (0,25 / 0,5) é embrião da PG COM
# sócio, que não é pendência de saída — a planilha do grupo dizia o mesmo separando
# em duas abas.
def _e_sociedade(cota, socio) -> bool:
    c = _to_num(cota)
    s = _to_num(socio)
    return (c is None or c == 0) and s is not None and s >= 1


def _embrioes_sociedade_pendentes() -> list:
    """Embriões em sociedade que ainda estão na PG.

    Regra do haras: a `EMBRIOES A ENTREGAR` NÃO serve aqui — ali só tem embrião
    vendido e não gestado, sem sociedade e sem vendido já gestado. O que vale é
    esta aba, com STATUS SOCIO e o embrião ainda em terra nossa."""
    locais = _receptoras_locais()
    wb = _load(_latest_estacao_master())
    ws = wb["ESTAÇÃO"]
    out = []
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        if i < 3 or r[0] is None or _s(r[35]) != SAFRA_ATUAL:
            continue
        if not _e_sociedade(r[5], r[6]):
            continue
        if _norm(r[17]) != "OK":            # não confirmado, não é pendência
            continue
        if r[21] is not None or r[23] is not None:   # abortou ou já pariu
            continue
        local = _norm(locais.get(_norm(r[11])))
        if local not in LOCAIS_RECEPTORA_NA_PG:      # já está com o sócio: saiu
            continue
        out.append({
            "nome": f"{_s(r[2])} x {_s(r[3])}",
            "receptora": _s(r[11]),
            "local": local,
            "estacao": _s(r[35]),
            "socio": _s(r[34]),
            "tipo": "SOCIEDADE",
            "especie": "EMBRIAO",
        })
    wb.close()
    return out


# Colunas de movimento do controle mensal: CONDICAO ATUAL (18) com sua DATA (19),
# CONDICAO FINAL (21) com DATA (22) e o LOCAL de destino (23). É daqui que sai a data
# da saída de quem não tem lançamento na aba SAIDAS-ENTRADAS.
COL_MENSAL_COND_DATA = 19
COL_MENSAL_COND_FINAL = 21
COL_MENSAL_COND_FINAL_DATA = 22
COL_MENSAL_LOCAL_FINAL = 23


def _fora_linha(acc: list, r, L, motivo: str):
    """Linha que o roster descartou, com o motivo. Serve pra auditar a contagem
    (ver tools/excel_headcount.py) sem reescrever os filtros em outro lugar — regra
    duplicada é regra que sai de sincronia."""
    def _col(i, data=False):
        if len(r) <= i:
            return None
        return (_dt(r[i]).isoformat() if _dt(r[i]) else None) if data else _s(r[i])

    acc.append({
        "nome": _s(r[L["nome"]]), "categoria": _s(r[L["categoria"]]),
        "status": _s(r[L["status"]]), "local": _s(r[L["local"]]),
        "cota": r[COL_MENSAL_COTAS] if len(r) > COL_MENSAL_COTAS else None,
        "condicao": _s(r[COL_MENSAL_CONDICAO]) if len(r) > COL_MENSAL_CONDICAO else None,
        "obs": _s(r[COL_MENSAL_OBS]) if len(r) > COL_MENSAL_OBS else None,
        # movimento: a data da condição é a data da saída de quem não passou pela aba
        "condicao_data": _col(COL_MENSAL_COND_DATA, data=True),
        "condicao_final": _col(COL_MENSAL_COND_FINAL),
        "condicao_final_data": _col(COL_MENSAL_COND_FINAL_DATA, data=True),
        "local_final": _col(COL_MENSAL_LOCAL_FINAL),
        "motivo": motivo})


def _plantel_por_status(src: Path | None = None, quando: date | None = None) -> dict:
    """Roster do plantel a partir do CONTROLE_DE_PLANTEL mensal, na pasta PLANTEL.

    `src` e `quando` servem pra reconstruir um mês PASSADO (o comitê pede o
    fechamento do mês do deck, não o estado de hoje). Sem eles — que é como o
    fechamento semanal chama —, nada muda: arquivo mais recente e todos os
    overrides de FORA_NA_MAO.

    Antes vinha do `CONTROLE PLANTEL.xlsx` da pasta ATUALIZACAO SEMANAL, que é de
    divulgação. As regras estão no cabeçalho do commit e resumidas abaixo; cada uma
    saiu de comparar nome a nome os dois rosters, não de suposição.

    O nome do animal NÃO é identidade aqui: o mensal batiza o potro
    (`PRINCIPE MN DA PAO GRANDE`) enquanto o semanal o descrevia pelo cruzamento
    (`MACHO LIBRA DA PAO GRANDE X OLIMPO DO MH`). Quem identifica é nome+MAE+PAI."""
    # só o fechamento semanal (sem src/quando) aplica a MOVIMENTAÇÕES por cima da
    # PLANTEL; o comitê reconstrói mês fechado e não muda
    semanal = src is None and quando is None
    if src is None:
        src = _latest_no_plantel("*CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx", "controle mensal")
    wb = _load(src)
    ws = wb["PLANTEL"]
    L = PLANTEL_LAYOUT_MENSAL
    overrides = _overrides_validos(quando)
    vistos, linhas, descartadas = {}, [], []
    fora = {"status": 0, "categoria": 0, "duplicado": 0}
    marca = False
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        # Até fev/2023 o fechamento tinha a coluna MARCA entre SUFIXO e NOME; sem ela
        # o layout é o de hoje, então a linha perde a coluna e segue igual. Sem isso
        # 2022 contava 0 animais (a série do comitê foi estendida em 30/11/2026).
        if i == L["linha1"] - 1:
            marca = len(r) > 3 and _norm(r[3]) == "MARCA"
        if marca:
            r = r[:3] + r[4:]
        if i < L["linha1"] or r[L["nome"]] is None:
            continue
        nome = _s(r[L["nome"]])
        if not nome:
            continue
        if not _status_conta(r[L["status"]]):
            fora["status"] += 1
            _fora_linha(descartadas, r, L, "status fora do plantel")
            continue
        if semanal and _fora_pela_movimentacao(nome, r[L["status"]]):
            fora["movimentacao"] = fora.get("movimentacao", 0) + 1
            _fora_linha(descartadas, r, L, "saiu pela MOVIMENTAÇÕES, PLANTEL desatualizada")
            continue
        if _norm(_sem_cotista(nome)) in overrides:
            fora["na_mao"] = fora.get("na_mao", 0) + 1
            _fora_linha(descartadas, r, L, "override manual (ver FORA_NA_MAO)")
            continue
        categoria = _norm(r[L["categoria"]])
        # Embrião com NASCIMENTO preenchido já é potro: o haras lança a data antes de
        # trocar a categoria. Em 19/11/2026 a LOUCURA x ESTEIO RECEP 17 nasceu, seguia
        # EMBRIAO, e a Fazenda saiu 89 contra 90 do relatório (174 x 173 no total).
        nasc = (_dt(r[COL_MENSAL_NASCIMENTO])
                if categoria == "EMBRIAO" and len(r) > COL_MENSAL_NASCIMENTO else None)
        ja_nasceu = bool(nasc) and nasc <= (quando or date.today())
        if categoria in CATEGORIAS_FORA_DO_HEADCOUNT and not ja_nasceu:
            fora["categoria"] += 1
            _fora_linha(descartadas, r, L, "embrião/receptora (conta em outra lista)")
            continue
        # Saiu do haras E a PG não tem cota nenhuma: acabou. Uma coisa só não basta —
        # animal no sócio segue no plantel enquanto a PG tem parte dele (29 estão
        # nessa situação), e vendido de cota zero que ainda não saiu continua aqui
        # (os 5 'vendido pendente saída', o PRADO). Juntas, as duas dizem que o
        # animal não é mais da casa nem está mais nela.
        cota = r[COL_MENSAL_COTAS] if len(r) > COL_MENSAL_COTAS else None
        condicao = _norm(r[COL_MENSAL_CONDICAO]) if len(r) > COL_MENSAL_CONDICAO else ""
        if condicao == CONDICAO_SAIU and (cota is None or not cota):
            fora["saiu_sem_cota"] = fora.get("saiu_sem_cota", 0) + 1
            _fora_linha(descartadas, r, L, "saiu do haras e sem cota")
            continue
        # REVERTIDO em 04/09/2026. Havia aqui uma exclusão de "compra não entregue"
        # baseada na OBS "o vendedor entregará", disparada pela ELEITA DA PAO
        # GRANDE. Leitura errada: ELEITA é DA PAO GRANDE e o STATUS='VENDIDO' é
        # venda NOSSA — o vendedor somos nós, o animal está na fazenda e sai da
        # conta só quando for entregue (aí o status vira 'VENDIDO E ENTREGUE').
        # Com a exclusão, FPG saía 88 contra 89 divulgados; sem ela, 71 animais +
        # 18 receptoras = 89, exato.
        mae = _s(r[COL_MENSAL_MAE]) if len(r) > COL_MENSAL_MAE else None
        pai = _s(r[COL_MENSAL_PAI]) if len(r) > COL_MENSAL_PAI else None
        chave = _chave_animal(nome, mae, pai)
        if chave in vistos:
            fora["duplicado"] += 1
            _fora_linha(descartadas, r, L, "linha repetida por cotista")
            continue
        # o nome sem cotista é o que vai para o roster: com o cotista, o mesmo animal
        # apareceria como saída de uma semana e entrada na outra ao mudar de sócio
        limpo = _sem_cotista(nome)
        vistos[chave] = limpo
        _dcond = _dt(r[COL_MENSAL_COND_DATA]) if len(r) > COL_MENSAL_COND_DATA else None
        _dfim = (_dt(r[COL_MENSAL_COND_FINAL_DATA])
                 if len(r) > COL_MENSAL_COND_FINAL_DATA else None)
        linhas.append({"nome": limpo, "categoria": _s(r[L["categoria"]]),
                       "status_plantel": _s(r[L["status"]]),
                       "local": _local_do_roster(r[L["local"]], r[L["status"]]),
                       "mae": mae, "pai": pai,
                       # movimento (ver _saidas_por_mudanca_de_local): data e destino
                       # de quem mudou de lugar sem passar pela aba SAIDAS-ENTRADAS
                       "condicao_data": _dcond.isoformat() if _dcond else None,
                       "condicao_final_data": _dfim.isoformat() if _dfim else None,
                       "local_final": (_s(r[COL_MENSAL_LOCAL_FINAL])
                                       if len(r) > COL_MENSAL_LOCAL_FINAL else None)})
    wb.close()
    if fora.get("na_mao"):
        print(f"  [marretada] {fora['na_mao']} linha(s) fora da contagem por override "
              f"manual — corrigir na origem e apagar de FORA_NA_MAO:")
        for k, motivo in overrides.items():
            print(f"    - {k}: {motivo}")
    compra_pend = fora.get("compra_nao_entregue", 0)
    extra = f", {compra_pend} compra(s) ainda não entregue(s)" if compra_pend else ""
    print(f"  [roster] {len(vistos)} animais em {src.name} "
          f"(fora: {fora['status']} por status, {fora['categoria']} embrião/receptora, "
          f"{fora['duplicado']} linha(s) repetida(s) por cotista{extra})")
    return {"roster": sorted(set(vistos.values())), "linhas": linhas,
            "descartadas": descartadas,
            "fonte": src.name, "roster_fonte": ROSTER_FONTE}


# CONTROLE_DE_PLANTEL mensal, aba PLANTEL: colunas que não estão no layout mínimo.
# MAE/PAI/NASCIMENTO são o que permite achar o potro sem depender do nome dele.
COL_MENSAL_MAE = 8
COL_MENSAL_PAI = 9
COL_MENSAL_NASCIMENTO = 10


# {produto sem cotista: data da coluna NASCIMENTO} de TODO o roster, qualquer data —
# separa a parição sem data da que nasceu antes da janela e só foi lançada agora
_NASC_ROSTER: dict = {}


def _nascimentos_do_roster(ini: date, fim: date) -> list:
    """Nascimentos da janela pela coluna NASCIMENTO do roster mensal.

    Por data e filiação, nunca por nome: o potro entra no roster com nome próprio
    (`PRINCIPE MN DA PAO GRANDE`) ou com o cruzamento (`MACHO LIBRA x OLIMPO`),
    e as duas formas convivem. Data e MAE/PAI existem nas duas."""
    src = _latest_no_plantel("*CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx", "controle mensal")
    wb = _load(src)
    ws = wb["PLANTEL"]
    L = PLANTEL_LAYOUT_MENSAL
    out, vistos = [], set()
    _NASC_ROSTER.clear()
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        if i < L["linha1"] or r[L["nome"]] is None:
            continue
        d = _dt(r[COL_MENSAL_NASCIMENTO]) if len(r) > COL_MENSAL_NASCIMENTO else None
        if d:
            _NASC_ROSTER[_sem_cotista(r[L["nome"]])] = d
        if not d or not (ini <= d <= fim):
            continue
        # Potro de dois donos vem em duas linhas, (CARLA) e (EDUARDO): é um
        # nascimento só. Em 19/11/2026 a LOUCURA x ESTEIO RECEP 17 contou duas vezes
        # (5 publicados, eram 4) e ficou sem receptora, porque o marcador no fim do
        # nome escondia o 'RECEP 17' do RE_PRODUTO.
        chave = _chave_animal(r[L["nome"]], r[COL_MENSAL_MAE], r[COL_MENSAL_PAI])
        if chave in vistos:
            continue
        vistos.add(chave)
        nome = _sem_cotista(r[L["nome"]])
        m = RE_PRODUTO.search(nome)
        out.append({
            "produto": nome,
            "mae": _s(r[COL_MENSAL_MAE]), "pai": _s(r[COL_MENSAL_PAI]),
            "receptora": m.group(1) if m else None,
            "socio": _limpa_socio(r[COL_MENSAL_NOME_SOCIO])
                     if len(r) > COL_MENSAL_NOME_SOCIO else None,
            "data": d.isoformat(),
            "local": _s(r[L["local"]]),
        })
    wb.close()
    return out


def _status_plantel_mensal() -> dict:
    """Vendidos pendentes e terceiros pela coluna STATUS PLANTEL do CONTROLE_DE_PLANTEL
    mensal. Devolve as listas cruas; quem chama decide o que é zero e o que é ausência."""
    src = _latest_no_plantel("*CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx", "controle mensal")
    wb = _load(src)
    ws = wb["PLANTEL"]
    L = PLANTEL_LAYOUT_MENSAL
    vendidos_pend, terceiros, soc_pend, marcado = [], [], [], False
    # A égua vendida em cotas tem UMA linha por cotista — PEDRITA DA PAO GRANDE
    # aparece como (CARLA) e (EDUARDO), e as duas estão 'VENDIDO PENDENTE DE SAIDA'
    # na fazenda. É um animal só: contar as duas dava 6 onde o haras publica 05.
    # Mesma deduplicação que o roster já faz em _plantel_por_status.
    vend_vistos, soc_vistos = set(), set()
    # NOME SOCIO / COTAS (%) ficam fora do layout mínimo porque só este trecho usa.
    # Indexado pela receptora do fim do nome: é o que o roster semanal e o mensal
    # têm em comum (o mensal escreve a data no meio e acentua o garanhão).
    socio_por_recep = {}
    cota_pg, socio_de = {}, {}
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        if i < L["linha1"] or r[L["nome"]] is None:
            continue
        nome = _s(r[L["nome"]])
        if not nome:
            continue
        status_plantel = _norm(r[L["status"]])
        # entregue/óbito já lançado na MOVIMENTAÇÕES não é mais pendente (PITAYA, 18/12/2026)
        if _fora_pela_movimentacao(nome, status_plantel):
            continue
        categoria, local = _norm(r[L["categoria"]]), _s(r[L["local"]])
        m_rec = RE_PRODUTO.search(_norm(nome))
        soc = _limpa_socio(r[COL_MENSAL_NOME_SOCIO]) if len(r) > COL_MENSAL_NOME_SOCIO else None
        if m_rec and soc:
            socio_por_recep[m_rec.group(1)] = soc
        obs = _norm(r[COL_MENSAL_OBS]) if len(r) > COL_MENSAL_OBS else ""
        contrato = _contrato_pendente(nome, obs)
        # comprador e cota das listas de pendentes: NOME SOCIO e COTAS (%) do próprio
        # controle. COTAS é a parte da PG em CADA linha de cotista (ORIANA tem CARLA e
        # EDUARDO), então a cota do comprador é 1 − a soma das linhas do animal.
        base = _sem_cotista(nome)
        v_cota = r[COL_MENSAL_COTAS] if len(r) > COL_MENSAL_COTAS else None
        if isinstance(v_cota, (int, float)):
            cota_pg[base] = cota_pg.get(base, 0.0) + float(v_cota)
        if soc:
            socio_de.setdefault(base, soc)
        if _e_vendido_pendente(status_plantel, local) and _sem_cotista(nome) not in vend_vistos:
            marcado = True
            vend_vistos.add(_sem_cotista(nome))
            # OBS: só o que diz algo a quem recebe a atualização. Era o texto do
            # STATUS ('VENDIDO PENDENTE SAIDA'), igual em toda linha de uma lista que
            # já se chama 'Vendidos pendentes'.
            vendidos_pend.append({"nome": _sem_cotista(nome), "local": local,
                                  "cota": None,
                                  "comprador": None, "tipo": "VENDA",
                                  "obs": contrato, "reposicao": False,
                                  "categoria": categoria,
                                  "especie": "EMBRIAO" if categoria == "EMBRIAO" else None})
        if STATUS_TERCEIRO in status_plantel:
            marcado = True
            terceiros.append({"nome": nome, "local": local, "categoria": categoria,
                              "status_plantel": _s(r[L["status"]]),
                              "especie": "EMBRIAO" if categoria == "EMBRIAO" else None})
        # Mesma regra dos vendidos: pendente de saída é quem ainda está aqui. A
        # GABRIELA ELFAR e o ORFEU MH2 seguem marcados na OBS, mas o LOCAL já é SOCIO
        # — são justamente as duas saídas desta semana. Contá-los punha 3 animais onde
        # o haras publica 01 (a LIBRA DA PAO GRANDE, essa sim ainda na fazenda).
        # A marca pode estar na OBS ou no STATUS (ver PREFIXO_SOCIEDADE_PENDENTE), e a
        # linha se repete por cotista — PRIMAVERA DA PAO GRANDE tem (CARLA) e (EDUARDO).
        soc_marca = (STATUS_SOCIEDADE_PENDENTE in obs
                     or PREFIXO_SOCIEDADE_PENDENTE in status_plantel)
        if (soc_marca and _norm(local) in LOCAIS_NA_PROPRIEDADE
                and _sem_cotista(nome) not in soc_vistos):
            soc_vistos.add(_sem_cotista(nome))
            soc_pend.append({"nome": _sem_cotista(nome), "local": local,
                             "categoria": categoria,
                             "obs": contrato or _s(r[COL_MENSAL_OBS]),
                             "especie": "EMBRIAO" if categoria == "EMBRIAO" else None})
    wb.close()
    for x in vendidos_pend + soc_pend:
        x["comprador"] = socio_de.get(x["nome"])
        pg = cota_pg.get(x["nome"])
        x["cota"] = round(min(1.0, max(0.0, 1 - pg)), 6) if pg is not None else None
    return {"fonte": src.name, "marcado": marcado,
            "vendidos_pendentes": vendidos_pend, "terceiros": terceiros,
            "sociedade_pendentes": soc_pend, "socio_por_recep": socio_por_recep}


# Marca DIRETA na ESTAÇÃO — ajuste combinado com o haras em 28/08/2026, ainda sem
# nenhuma linha lançada nos dois arquivos daquela data. Coluna OBSERVAÇÃO (AF,
# índice 31) = 'pendente de saída' quando STATUS (AG, índice 32) é VENDIDO ou
# SOCIO. Vira A fonte assim que tiver linha marcada — mais direta que os dois
# jeitos indiretos abaixo (ENTREGAR pra venda, COTAS/SÓCIO EMBRIÃO pra
# sociedade), que ficam só de fallback enquanto a coluna está vazia.
COL_ESTACAO_OBS = 31
COL_ESTACAO_STATUS = 32
STATUS_ESTACAO_VENDA = "VENDIDO"
STATUS_ESTACAO_SOCIO = "SOCIO"


def _embrioes_pendentes_estacao() -> list:
    """Embriões marcados pendentes de saída direto na ESTAÇÃO. Vazio até o haras
    começar a marcar — quem chama trata lista vazia como 'ainda sem marca',
    não como 'não há pendência'."""
    # AJUSTE NA MARRETADA (28/08/2026) — só nesta exibição do hub, pra liberar o
    # relatório sem esperar o haras corrigir a fonte: LIBRA DA PAO GRANDE x LATINO
    # DA PAO GRANDE está com STATUS='SOCIO' na ESTAÇÃO, mas o comprador (LAEL) é
    # 100% dono, não é sociedade de verdade — STATUS mal marcado na origem. TIRAR
    # esta exclusão assim que o STATUS da linha virar VENDIDO na planilha (aí ela
    # entra sozinha em 'vendidos', sem precisar disto aqui).
    EXCECAO_TEMP_NAO_SOCIEDADE = {("LIBRA DA PAO GRANDE", "LATINO DA PAO GRANDE")}

    locais = _receptoras_locais()
    master = _latest_estacao_master()
    wb = _load(master)
    ws = wb["ESTAÇÃO"]
    out = []
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        if i < 3 or r[2] is None:
            continue
        obs = _norm(r[COL_ESTACAO_OBS]) if len(r) > COL_ESTACAO_OBS else ""
        if "PENDENTE" not in obs or "SAIDA" not in obs:
            continue
        if (_s(r[2]), _s(r[3])) in EXCECAO_TEMP_NAO_SOCIEDADE:
            continue
        status = _norm(r[COL_ESTACAO_STATUS]) if len(r) > COL_ESTACAO_STATUS else ""
        if status == STATUS_ESTACAO_VENDA:
            tipo = "VENDA"
        elif status == STATUS_ESTACAO_SOCIO:
            tipo = "SOCIEDADE"
        else:
            print(f"  [embriões] {_s(r[2])} x {_s(r[3])}: OBS marca pendente de "
                  f"saída mas STATUS ({_s(r[COL_ESTACAO_STATUS])!r}) não é "
                  f"VENDIDO nem SOCIO — fora da conta, conferir")
            continue
        # categoria/local no mesmo formato das outras linhas da tabela (animal e
        # sociedade-por-OBS) — sem isto a linha aparecia com LOCAL/CATEGORIA em
        # branco no dashboard, e foi isso que gerou a dúvida do haras em 28/08/2026:
        # a marca nova já tinha pego a linha certa, só faltava exibir completo.
        local = _norm(locais.get(_norm(r[11]))) if len(r) > 11 else None
        out.append({
            "nome": f"{_s(r[2])} x {_s(r[3])}", "local": local, "categoria": "EMBRIAO",
            "cota": None, "comprador": _s(r[34]) if len(r) > 34 else None,
            "tipo": tipo, "obs": _s(r[COL_ESTACAO_OBS]), "reposicao": False,
            "especie": "EMBRIAO",
        })
    wb.close()
    return out


# Embrião comercial pendente de saída: aba ENTREGAR do "EMBRIOES A ENTREGAR - A
# RECEBER". 'Cota PG' < 1 = sociedade; = 1 = venda 100%.
#
# PRONTO tem DOIS estados e só um deles é pendência de saída:
#   PRONTO - AGUARDANDO ENTREGA  (4)  o embrião vai embora  -> PENDENTE
#   PRONTO - NASCE NA PG         (3)  o produto nasce aqui  -> NÃO é pendência
# Casar só o prefixo 'PRONTO' misturava os dois e inflava o card de sociedade em 3.
# Os demais estados — A FAZER, ENTREGUE, NASCIDO, CANCELADO, REPOSIÇÃO — já ficavam
# de fora. A aba EMBRIOES VENDIDOS do "Animais para sair" está vazia e não é usada.
# Pendente de saída = PRONTO para entregar, e só. 'A fazer' e 'Em andamento' são
# venda fechada sem embrião produzido (Eduardo, 20/09/2026).
EMB_STATUS_PENDENTE = "AGUARDANDO ENTREGA"


def _embrioes_pendentes(ini: date | None = None, fim: date | None = None) -> list:
    """Embriões PRONTOS para entrega, tipo SOCIEDADE (cota parcial) ou VENDA.

    PENDENTE DE SAÍDA É SÓ O QUE ESTÁ PRONTO PARA ENTREGAR (Eduardo, 20/09/2026):
    embrião 'A fazer' é venda fechada sem embrião produzido, e não ocupa fila de
    saída. Antes entrava por duas portas — a venda lançada dentro da janela e um
    registro em disco que a mantinha depois —, e foi assim que o NATUREZA DA PAO
    GRANDE x LEGITIMO ELFAR ('A fazer', vendido em 07/09/2026) apareceu no card.
    As duas portas saíram; quem manda é a coluna 'Status embrião'."""
    wb = _load(EMB_COMERCIAIS)
    ws = wb["ENTREGAR"]
    out, cols, ficam, novos = [], None, [], []
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        if i == 3:
            cols = {n: _col_idx(r, n) for n in
                    ("ID Embrião", "Doadora", "Garanhão", "Comprador", "Cota PG",
                     "Status embrião", "Observação", "Data venda")}
            continue
        # Linha sem ID ainda é venda: o ID entra depois. Exigir ID descartava a
        # venda recém-digitada — em 10/09/2026 o embrião NATUREZA DA PAO GRANDE x
        # LEGITIMO ELFAR (venda de 07/09, VENDA DIRETA) não chegava nem a ser
        # avaliado. Identidade cai para doadora x garanhão quando falta o ID.
        if cols is None or (r[cols["ID Embrião"]] is None and r[cols["Doadora"]] is None):
            continue
        status = _norm(r[cols["Status embrião"]])
        if EMB_STATUS_PENDENTE not in status:
            if status.startswith("PRONTO"):
                ficam.append(f'{_s(r[cols["ID Embrião"]])} ({_s(r[cols["Status embrião"]])})')
            # venda desta semana que ainda não tem embrião pronto: fora do card, mas
            # visível na rodada — é dela que vem a pergunta "cadê o que vendi".
            elif ini and fim and cols.get("Data venda") is not None:
                dv = _dt(r[cols["Data venda"]])
                if dv and ini <= dv <= fim:
                    novos.append(f'{_s(r[cols["Doadora"]])} x {_s(r[cols["Garanhão"]])}'
                                 f' [{_s(r[cols["Status embrião"]]) or "sem status"}]')
            continue
        cota = r[cols["Cota PG"]]
        # Cota ZERADA é 100% vendido (regra do Arthur, 11/09/2026), não sociedade:
        # a coluna guarda a fatia que fica com a PG, e zero quer dizer que não
        # sobrou nada. Só cota ENTRE 0 e 1 é sociedade.
        try:
            parcial = cota is not None and 0 < float(cota) < 1
        except (TypeError, ValueError):
            parcial = False
        out.append({
            "nome": f'{_s(r[cols["Doadora"]])} x {_s(r[cols["Garanhão"]])}',
            "id": _s(r[cols["ID Embrião"]]), "local": None, "cota": cota,
            "comprador": _s(r[cols["Comprador"]]),
            "tipo": "SOCIEDADE" if parcial else "VENDA",
            "obs": _s(r[cols["Status embrião"]]), "reposicao": False,
            "especie": "EMBRIAO",
        })
    if ficam:
        print(f"  [embriões] {len(ficam)} pronto(s) que NÃO saem, fora da pendência: "
              + "; ".join(ficam))
    if novos:
        print(f"  [embriões] {len(novos)} venda(s) da semana FORA dos pendentes de "
              f"saída — o embrião ainda não está pronto: " + "; ".join(novos))
    wb.close()
    return out


def build_pendentes(rep: Report):
    plantel = _plantel_por_status()
    rep.roster = plantel["roster"]
    _LINHAS_BRUTAS["roster"] = plantel["linhas"]
    # as descartadas vêm junto: é nelas que está a CAUSA de quem sumiu do roster
    # (ver _saidas_por_mudanca_de_local)
    _LINHAS_BRUTAS["roster_descartadas"] = plantel["descartadas"]
    rep.fontes["roster_plantel"] = plantel["fonte"]

    # O "Animais para sair" saiu do pipeline: mora na pasta de divulgação (o que foi
    # enviado ao grupo), está congelado em 24/07/2026 e só alimentava a marcação de
    # reposição, que já era apenas um aviso. Vendido pendente vem do STATUS PLANTEL do
    # controle mensal; sociedade, da aba ESTAÇÃO.
    pend = []
    pend_emb = _embrioes_pendentes(date.fromisoformat(rep.semana_inicio),
                                   date.fromisoformat(rep.semana_fim))

    # VENDIDOS PENDENTES: fonte é o STATUS PLANTEL do controle mensal. O "Animais para
    # sair" só entra se ninguém estiver marcado lá — e aí com aviso, porque ele está
    # congelado desde 24/07/2026 e perde os marcados depois disso.
    mensal = _status_plantel_mensal()
    rep.fontes["status_plantel"] = mensal["fonte"]
    _SOCIO_ROSTER.clear()
    _SOCIO_ROSTER.update(mensal.get("socio_por_recep") or {})
    mensal_terceiros_embrioes = [t for t in mensal["terceiros"]
                                 if t.get("especie") == "EMBRIAO"]
    # ERRADO até 28/08/2026: usava DE TERCEIRO + CATEGORIA=EMBRIAO do roster mensal,
    # porque coincidiu em número (2) com o relatório de uma semana ("07 = 05 animais
    # e 02 embriões"). O haras confirmou direto: essas 2 linhas (HORAH..., BEGONIA...)
    # NÃO são pendência de saída — são embrião de TERCEIRO na propriedade, outra
    # coisa (mesmo raciocínio de 'terceiros = vendidos' logo abaixo, que já tinha
    # sido corrigido por coincidência igual). O embrião de venda pendente de
    # verdade é o de cota 100% em EMB_COMERCIAIS/ENTREGAR, 'Pronto - Aguardando
    # Entrega' — é o que _embrioes_pendentes() já lia, sem ninguém consumir.
    emb_estacao = _embrioes_pendentes_estacao()

    def _chave_emb(x):
        """doadora x garanhão, sem a cauda de data/receptora.

        A mesma prenhez aparece com nomes diferentes nas duas fontes: na comercial
        é 'ADRENALINA DA PAO GRANDE x XODO PORTEIRA AZUL' e no roster é a mesma
        coisa mais '14/03/2026 RECEP 532'. Deduplicar pelo nome cru contava o
        embrião duas vezes."""
        n = _norm(x.get("nome"))
        n = re.split(r"\s+\d{1,2}/\d{1,2}/\d{2,4}|\s+RECEP", n)[0]
        return " ".join(n.split())

    def _uniao_emb(principal, complemento):
        vistos = {_chave_emb(x) for x in principal}
        return principal + [x for x in complemento if _chave_emb(x) not in vistos]

    # FONTE do embrião pendente é a planilha comercial (EMB_COMERCIAIS/ENTREGAR,
    # coluna 'Status embrião') — decisão do Arthur em 11/09/2026. A marca da ESTAÇÃO
    # entra como COMPLEMENTO, não como substituta: antes ela vencia sempre que
    # existisse, e escondia o que só a comercial tem — o NATUREZA DA PAO GRANDE x
    # LEGITIMO ELFAR, vendido em 07/09, ficava invisível nos dois cards.
    vend_embrioes = _uniao_emb([e for e in pend_emb if e["tipo"] == "VENDA"],
                               [e for e in emb_estacao if e["tipo"] == "VENDA"])
    # REPOSIÇÃO não é venda pendente: o animal está saindo para repor outro, não para
    # um comprador. O STATUS PLANTEL não tem essa marca — ela vive na coluna de obs do
    # Animais para sair —, então cruzamos os dois pelo núcleo do nome. Essa regra
    # existia antes da migração para o STATUS PLANTEL e se perdeu no caminho: era o que
    # separava os nossos 5 dos 4 do relatório.
    # REPOSIÇÃO CONTA. Cheguei a excluir, apoiado num rascunho de relatorio que dizia
    # "04 animais"; a conferencia por movimentacao derrubou isso — o STATUS PLANTEL tem
    # 5 marcados e o relatorio fechado diz "05 animais", reposicao inclusa. Fica so o
    # aviso, porque a natureza da saida e diferente e alguem pode querer separar.
    reposicoes = {_nucleo_nome(x["nome"]) for x in pend if x["reposicao"]}
    # ZERO ANIMAL PENDENTE É ESTADO, NÃO FALTA DE DADO. Havia aqui um `else` que, sem
    # nenhum 'VENDIDO PENDENTE' no STATUS PLANTEL, caía no 'Animais para sair' —
    # arquivo que já tinha saído do pipeline (`pend` é sempre vazio) — e, de quebra,
    # largava `vend_embrioes`. Em 25/09/2026 o haras entregou os 5 animais vendidos
    # de uma vez e o LIBRA DA PAO GRANDE x OLIMPO DO MH (PG-E-064, 'Pronto -
    # Aguardando Entrega') sumiu do card junto, sem ter mudado nada na planilha.
    marcados = mensal["vendidos_pendentes"]
    repostos = [x for x in marcados if _nucleo_nome(x["nome"]) in reposicoes]
    if repostos:
        print("  [pendentes] entre os vendidos pendentes ha reposição (sai para "
              "repor outro animal, nao para comprador): "
              + "; ".join(x["nome"] for x in repostos))
    vendidos = marcados + vend_embrioes
    fonte_vendidos = "status_plantel"

    # SOCIEDADE pendente = animais + embriões (regra do relatório desde 07/08/2026).
    # Até 28/08/2026 não havia marca viva pra animal em sociedade — só o "Animais
    # para sair", congelado em 24/07 — e soc_animais ficava sempre vazio (o
    # relatório de 21/08 confirmava: "01 (embrião)", nenhum animal). O haras passou
    # a marcar direto na coluna OBS do roster mensal com a frase
    # STATUS_SOCIEDADE_PENDENTE, mesma ideia do VENDIDO PENDENTE SAIDA — então a
    # fonte agora é viva e o teste vira leitura direta, igual aos vendidos.
    # A marca de sociedade vive na OBS do roster mensal, e a linha marcada pode ser
    # de EMBRIÃO — foi o caso em 10/09/2026 com 'ADRENALINA DA PAO GRANDE X XODO
    # PORTEIRA AZUL 14/03/2026 RECEP 532' (CATEGORIA=EMBRIAO), que entrava no card
    # de ANIMAIS: 4 animais / 0 embriões, contra "03" do relatório, que conta
    # animal. Separar por categoria acerta os dois cards e mantém o total.
    soc_animais = [x for x in mensal["sociedade_pendentes"]
                   if _norm(x.get("categoria")) != "EMBRIAO"]
    soc_emb_roster = [x for x in mensal["sociedade_pendentes"]
                      if _norm(x.get("categoria")) == "EMBRIAO"]
    # Embrião de sociedade: preferência é a marca direta na ESTAÇÃO (ver
    # _embrioes_pendentes_estacao, ajuste de 28/08/2026). Sem marca ainda, cai no
    # jeito indireto anterior — aba de sócios do grupo (COTAS/SÓCIO EMBRIÃO,
    # sem parto nem aborto).
    # SOCIEDADE continua saindo da marca (ESTAÇÃO, senão a indireta pela aba de
    # sócios). A planilha comercial tem 3 embriões de cota parcial em 'Pronto -
    # Aguardando Entrega' e a liberação do haras conta 3 — só os ANIMAIS —, então
    # puxar sociedade de lá inflava o card sem respaldo. A comercial manda só na
    # VENDA, que foi o que o Arthur pediu (o NATUREZA).
    if emb_estacao:
        soc_embrioes = [e for e in emb_estacao if e["tipo"] == "SOCIEDADE"]
    else:
        soc_embrioes = _embrioes_sociedade_pendentes()
    # embrião marcado na OBS do roster entra junto, sem duplicar — pela chave sem
    # data/receptora (_chave_emb), senão a mesma prenhez entra duas vezes com nomes
    # diferentes, que foi o que aconteceu com o ADRENALINA x XODO em 11/09/2026
    soc_embrioes = _uniao_emb(soc_embrioes, soc_emb_roster)
    sociedade = soc_animais + soc_embrioes
    rep.fontes["embrioes_pendentes"] = EMB_COMERCIAIS.name

    # TERCEIROS NA PROPRIEDADE = o que é de terceiro e ainda está aqui, ou seja, os
    # PENDENTES DE SAÍDA — é o que o próprio relatório diz no rótulo da linha:
    # "Total terceiros: 08 (vendidos pendentes)".
    #
    # NÃO é a contagem de STATUS PLANTEL 'DE TERCEIRO'. Aquilo são doadoras, matriz,
    # receptora e embriões de terceiro que passaram pela estação: em 14/08/2026 dava 8
    # e batia com o relatório por coincidência de número, não por ser a mesma coisa.
    # Nenhuma das 8 linhas está no roster do plantel, e 7 das 8 estão fora da fazenda.
    #
    # "NA PROPRIEDADE" é presença física — embrião não ocupa espaço, então não conta
    # aqui mesmo sendo 'vendido pendente'. Em 14/08 os dois totais empatavam (8 e 8,
    # sem embrião no lote), o que escondia a diferença; em 28/08 o relatório abriu os
    # dois: linha 4 "05 (vendidos pendentes)" só animal, linha 5 "07 (05 animais e 02
    # embriões)" com embrião. `terceiros = vendidos` tratava as duas linhas como a
    # mesma contagem e ficou errado assim que apareceu embrião no lote.
    terc_embrioes = [t for t in vendidos if t.get("especie") == "EMBRIAO"]
    terc_animais = [t for t in vendidos if t.get("especie") != "EMBRIAO"]
    terceiros = terc_animais

    # DOADORAS DE TERCEIROS: doadora de terceiro que está NA PROPRIEDADE — fazenda ou
    # arrendamento. As marcadas em LOCAL 'OUTROS' não contam: 'OUTROS' é para onde o
    # animal vai quando deixa o haras (a aba MOVIMENTAÇÕES registra "MUDOU O LOCAL PARA
    # OUTROS" nas saídas), e nenhuma delas aparece no roster do plantel. Contá-las dava
    # 4 onde o relatório escreve "--".
    de_terceiro = mensal["terceiros"]
    doadoras_terc = [t for t in de_terceiro
                     if t["categoria"] == "DOADORA"
                     and _norm(t["local"]) in LOCAIS_NA_PROPRIEDADE]
    fora = [t for t in de_terceiro
            if t["categoria"] == "DOADORA" and _norm(t["local"]) not in LOCAIS_NA_PROPRIEDADE]
    if fora:
        print(f"  [terceiros] {len(fora)} doadora(s) de terceiro fora da propriedade, "
              f"não contadas: " + "; ".join(f"{t['nome']} ({t['local']})" for t in fora))
    if not mensal["marcado"]:
        print(f"  [terceiros] nenhuma linha marcada com {STATUS_TERCEIRO} ou "
              f"{STATUS_VENDIDO_PENDENTE} em {mensal['fonte']}")

    rep.terceiros.update({
        "vendidos_pendentes": len(vendidos),
        "vendidos_pendentes_animais": len(terc_animais),
        "vendidos_pendentes_embrioes": len(terc_embrioes),
        "vendidos_pendentes_fonte": fonte_vendidos,
        "sociedade_pendentes": len(sociedade),
        "sociedade_pendentes_animais": len(soc_animais),
        "sociedade_pendentes_embrioes": len(soc_embrioes),
        "terceiros_propriedade": len(terceiros),
        "terceiros_animais": len(terc_animais),
        "terceiros_embrioes": len(terc_embrioes),
        "doadoras_terceiros": len(doadoras_terc) if doadoras_terc else None,
        "outros_terceiros": None,
    })
    rep.detalhe["doadoras_terceiros"] = doadoras_terc
    rep.detalhe["terceiros_propriedade"] = terceiros
    rep.detalhe["terceiros_vendidos"] = vendidos          # vendidos pendentes (KPI seção 5)
    # A lista de vendidos pendentes vai logo abaixo da seção 4 (é o mesmo conjunto do
    # "Total terceiros", já que o relatório oficial escreve "05 (vendidos pendentes)"
    # — as duas linhas SÃO a mesma coisa). Embrião pendente de venda tem lista própria
    # na seção 5, porque não é "terceiro na propriedade": embrião não ocupa espaço.
    rep.detalhe["terceiros_vendidos_embrioes"] = terc_embrioes
    # ANIMAIS e EMBRIÕES em listas separadas: são dois cards distintos no relatório
    # ("Animais em sociedade pendentes de saída" e "Embriões em sociedade aguardando
    # entrega"), e juntar os dois fazia a tabela de animais mostrar 4 com um EMBRIAO
    # no meio (ADRENALINA x XODO RECEP 532), contra os 3 da liberação.
    rep.detalhe["terceiros_sociedade"] = soc_animais
    rep.detalhe["terceiros_sociedade_embrioes"] = soc_embrioes
    # lista completa da seção 5 = o que os dois KPIs contam. Era `pend + pend_emb` (só
    # o "Animais para sair"), então os marcados no STATUS PLANTEL não apareciam.
    rep.detalhe["pendentes_saida"] = vendidos + sociedade
    rep.detalhe["contratos_pendentes"] = [
        {"lote": lote, "animal": nome, "categoria": cat, "pendencia": pend}
        for lote, nome, cat, pend in CONTRATOS_PENDENTES]


def _latest_animais_sair() -> Path:
    """'Animais para sair*.xlsx' — hoje só sociedade pendente (vendidos migraram pro
    STATUS PLANTEL). Pasta canônica é VENDAS/SAIDA DE ANIMAIS VENDIDOS."""
    return _resolver(ANIMAIS_SAIR_GLOB, ANIMAIS_SAIR_DIRS, "sociedade pendente",
                     requer_aba="ANIMAIS VENDIDOS")


# ------------------------------------------------------------------
# Δ headcount vs run anterior (histórico local leve, automático)
# ------------------------------------------------------------------
def build_headcount_delta(rep: Report, fim: date):
    HIST_HEADCOUNT.parent.mkdir(parents=True, exist_ok=True)
    hist = {}
    if HIST_HEADCOUNT.exists():
        try:
            hist = json.loads(HIST_HEADCOUNT.read_text(encoding="utf-8"))
        except Exception:
            hist = {}
    total = rep.headcount.get("total")
    # run anterior = maior data < fim
    prev = None
    for k in sorted(hist):
        if k < fim.isoformat():
            prev = hist[k]
    if prev is not None and total is not None:
        rep.headcount["delta"] = total - prev.get("total", total)
    else:
        rep.headcount["delta"] = None

    # Δ do TOTAL nao e o mesmo que o Δ do relatorio.
    # O relatorio escreve '+02 / -01' contando so ANIMAIS: 2 potros nascidos, 1
    # vendido. As receptoras que foram pro socio sairam da contagem (-2) e nao
    # aparecem ali. Resultado em 21/08/2026: total 203 -> 202 = -1, animais
    # 143 -> 144 = +1. As duas contas estao certas, medem coisas diferentes — e
    # comparar a nossa do total contra a dele de animais dava divergencia falsa.
    # Nas semanas sem movimento de receptora as duas coincidem, e por isso o
    # problema so apareceu quando duas receptoras sairam na mesma semana.
    det = rep.headcount.get("detalhe") or {}
    tg = det.get("TOTAL GERAL") or {}
    ani, rec = tg.get("animais"), tg.get("receptoras")
    pa, pr = prev.get("animais") if prev else None, prev.get("receptoras") if prev else None
    rep.headcount["delta_animais"] = (ani - pa) if None not in (ani, pa) else None
    rep.headcount["delta_receptoras"] = (rec - pr) if None not in (rec, pr) else None
    atual = {"total": total, "fpg": rep.headcount.get("fazenda_pg"),
             "arr": rep.headcount.get("arrendamento"),
             "cte": rep.headcount.get("cte"), "cen": rep.headcount.get("central"),
             "soc": rep.headcount.get("socio"),
             # abertura animais/receptoras: base do Δ de animais, que e o que o
             # relatorio publica
             "animais": tg.get("animais"), "receptoras": tg.get("receptoras")}
    # CONTAGEM idêntica à da semana passada, local por local, quase sempre significa
    # que a aba não foi atualizada — não que nada mudou. Em 31/07/2026 isso aconteceu:
    # o snapshot repetiu 205 de 24/07, Δ saiu 0, e o relatório oficial dizia 204 / -01.
    if prev is not None and atual == prev:
        print(f"  [headcount] CONTAGEM idêntica à de {max(k for k in hist if k < fim.isoformat())} "
              f"em todos os locais ({total} total) — conferir se a aba foi atualizada; "
              f"Δ desta semana sai 0 por isso")
    # grava snapshot desta run (idempotente por data)
    hist[fim.isoformat()] = atual
    _grava_estado(HIST_HEADCOUNT, hist)


# ------------------------------------------------------------------
# Seção 4 — TERCEIROS / COMERCIAIS (embriões a entregar / a receber)
# ------------------------------------------------------------------
def build_comerciais(rep: Report):
    wb = _load(EMB_COMERCIAIS)
    painel = {}
    ws = wb["PAINEL"]
    grid = list(ws.iter_rows(values_only=True))
    for r in grid:
        cells = [_s(c) for c in r]
        for j, c in enumerate(cells):
            if c and c.upper() in ("A FAZER", "EM ANDAMENTO", "TOTAL VENDIDOS", "TOTAL COMPRADOS"):
                # o número costuma estar mais à direita na mesma linha
                nums = [x for x in r if isinstance(x, (int, float))]
                if nums:
                    painel[c] = nums[-1]
    rep.terceiros = {"painel": painel}
    # tabelas detalhe
    def _tab(sheet, hdr_row=3):
        ws = wb[sheet]
        data = list(ws.iter_rows(values_only=True))
        hdr = [_s(c) for c in data[hdr_row - 1]]
        rows = []
        for r in data[hdr_row:]:
            if all(c is None for c in r):
                continue
            if _s(r[0]) is None and _s(r[1]) is None:
                continue
            rows.append({(hdr[i] or f"c{i}"): _s(v) for i, v in enumerate(r) if hdr[i]})
        return rows
    rep.detalhe["a_entregar"] = _tab("ENTREGAR")
    rep.detalhe["a_receber"] = _tab("RECEBER")
    wb.close()


# ------------------------------------------------------------------
# Orquestração
# ------------------------------------------------------------------
def _calendario_dos_snapshots(hist: dict) -> list:
    """Seletor = semanas com snapshot (docx-semente ou capturadas pelo script).
    Chave = data de referência (fim da semana). Janela = docx anterior+1 .. este."""
    keys = sorted(k for k in hist if _is_iso(k))
    semanas = []
    ate_ant = None
    for wid in keys:
        ref = date.fromisoformat(wid)
        # `ate` = último dia da semana: a sexta, ou a segunda de SEMANAS_ESTENDIDAS. A
        # semana seguinte começa no dia depois dele, e é por ele que o PDF datado do
        # dia do run acha a sua semana.
        ate = SEMANAS_ESTENDIDAS.get(wid, wid)
        ini = (date.fromisoformat(ate_ant) + timedelta(days=1)) if ate_ant else (ref - timedelta(days=7))
        semanas.append({
            "id": wid,
            "ini": ini.isoformat(),
            "fim": wid,
            "ate": ate,
            "iso": ref.isocalendar()[1],
            "source": hist[wid].get("source"),
        })
        ate_ant = ate
    return semanas


def _is_iso(s: str) -> bool:
    try:
        date.fromisoformat(s)
        return True
    except (ValueError, TypeError):
        return False


def build_report(ini: date, fim: date, congela: bool = True, forcar: bool = False) -> Report:
    """Calcula a semana e, com `congela`, grava o estado dela em _cache.

    `congela=False` só calcula: é o modo de quem roda semana passada para conferir
    (PGSemanalValidar). Congelar semana anterior a outra já congelada grava nela o
    estado de HOJE — headcount, receptoras e pendentes são retrato do momento — e
    por isso só passa com `forcar`, que o PGSemanal.py liga com --forcar. A trava
    ficava só no PGSemanal.py, e quem chamava build_report direto passava por fora."""
    global _CONGELA
    semana = sexta_da_semana(fim).isoformat()
    if congela and not forcar:
        posteriores = sorted(w for w in _load_hist() if _is_iso(w) and w > semana)
        if posteriores:
            raise RuntimeError(
                f"a semana {semana} é anterior a semana(s) já congelada(s) "
                f"({', '.join(posteriores)}): congelar agora gravaria nela o estado de hoje. "
                f"Para só conferir, build_report(..., congela=False); para regravar de "
                f"propósito, forcar=True (PGSemanal.py --forcar).")
    _CONGELA = congela
    try:
        return _monta_report(ini, fim)
    finally:
        _CONGELA = True


def _monta_report(ini: date, fim: date) -> Report:
    rep = Report(semana_inicio=ini.isoformat(), semana_fim=fim.isoformat())
    # ANTES dos builds: build_movimentacao -> _transferencias_internas compara com o
    # snapshot da semana anterior usando `wid < rep.semana_atual`. Atribuído depois,
    # semana_atual era "" ali, nenhuma semana passava no teste e o diff caía sempre no
    # bootstrap contra o arquivo anterior de receptoras — em 14/08/2026 isso recontou
    # as 14 transferências de 07/08 (o diff real dos snapshots é 0).
    # Chave do snapshot = sexta da semana, não o dia do run (ver sexta_da_semana).
    # A janela em si (semana_inicio/semana_fim) continua sendo a real.
    rep.semana_atual = sexta_da_semana(fim).isoformat()
    global _SEMANA_EM_CURSO
    _SEMANA_EM_CURSO = rep.semana_atual          # liga o fallback das receptoras
    build_producao(rep, ini, fim)
    build_receptoras(rep)
    build_headcount(rep)
    build_headcount_delta(rep, fim)
    build_movimentacao(rep, ini, fim)
    build_comerciais(rep)
    build_pendentes(rep)
    rep.docx_ref = _load_docx_ref()               # relatórios oficiais (validação + seed do 1º caso)
    rep.detalhe["cancelamentos_pendentes"] = _cancelamentos_pendentes(rep)
    _compute_movimento(rep)                       # saídas/entradas = diff da população contada
    _paricoes_do_roster(rep)                      # potro no roster sem parição na ESTAÇÃO
    _registra_caminhos(rep)                       # pasta de cada fonte, p/ auditoria
    _aplica_manual(rep)                           # campos sem fonte de planilha
    # ANTES do piso: o acumulado da safra soma as confirmações que só a planilha de
    # receptoras tem, e o piso precisa gravar o número já com elas — senão a semana
    # seguinte publica o valor sem esse pedaço.
    _compute_confirmados_diff(rep)                # confirmados na semana = diff de confirmados (forward)
    _acumulado_nunca_cai(rep)                     # agregador da safra, nao cai
    # UMA vez, no fim: chamado no meio do caminho ele via as entradas ainda sem os
    # nascimentos e acusava movimentacao fantasma que se resolvia duas linhas depois
    _conferir_delta(rep)
    _avisar_pasta_de_saida()
    _avisar_fontes_velhas(ini, fim)                # só avisa; lê o que tiver
    _arquivar_linhas(rep)                         # historico linha a linha
    _persist_snapshot(rep)                        # congela snapshot CALCULADO desta semana
    rep.calendario = _calendario_dos_snapshots(rep.snapshots)
    return rep


def _load_hist() -> dict:
    if HIST_SNAPSHOTS.exists():
        try:
            return json.loads(HIST_SNAPSHOTS.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _populacao_contada(roster, receptoras_locais) -> list:
    """Conjunto que o headcount conta: animais do plantel + receptoras nos NOSSOS
    locais. Receptora que vai pro sócio sai da contagem (CONTAGEM só tem receptora
    na fazenda e no arrendamento), então tem de contar como saída."""
    return sorted(set(roster or []) | set(receptoras_locais or {}))


def _descreve_mov(nome: str, info_ant: dict, info_atual: dict) -> dict:
    """Uma saída/entrada com contexto: '309' virou 'receptora 309, prenha de JAVA x
    QUEBRUTO, Pao Grande -> sócio'."""
    ant, atual = info_ant.get(nome), info_atual.get(nome)
    ref = atual or ant or {}
    return {
        "animal": nome,
        "tipo": "RECEPTORA" if (ant or atual) else "ANIMAL",
        "local_saida": (ant or {}).get("local"),
        "local_entrada": (atual or {}).get("local"),
        "status": ref.get("status"),
        "embriao": ref.get("embriao"),
        "obs": ref.get("obs"),
    }


def _roster_congelado(semana: str) -> list:
    """Roster da última semana congelada antes desta, RENORMALIZADO com as regras
    de hoje.

    O snapshot guarda o nome como a normalização daquele dia produziu. Quando a
    regra muda, o mesmo animal parece outro: em 04/09/2026 a correção do cotista
    no meio do nome transformou 'MACHO ... (CARLA) 17/08/2024 RECEP 46' em
    'MACHO ... 17/08/2024 RECEP 46', e o diff leu isso como potro NOVO — virou
    parição da safra e somou +1 no acumulado da estação, que o piso então travou
    em 2 contra 1 divulgado. Renormalizar na leitura faz o diff comparar maçã
    com maçã mesmo depois de mexer na normalização."""
    hist = _load_hist()
    for wid in sorted(hist, reverse=True):
        if wid < semana and hist[wid].get("roster"):
            return sorted({_sem_cotista(x) for x in hist[wid]["roster"]})
    return []


# Receptora comprada ainda sem número: a MOVIMENTAÇÕES escreve 'RECEPTORA S/N 1' e a
# planilha de receptoras 'RECEP 01' (compra de 26/11/2026, três delas). Sem uma chave
# só, a entrada não achava a receptora, caía como fora da contagem e o Δ saiu +0/-3
# com as três já somadas no headcount.
RE_RECEP_SEM_NUMERO = re.compile(r"^(?:RECEP(?:TORA)?|S\s*/?\s*N)\s*0*(\d+)$")


def _chave_recep_mov(k: str) -> str:
    """'RECEP 01' e 'S/N 1' -> 'S/N 1'; receptora numerada passa como veio."""
    m = RE_RECEP_SEM_NUMERO.match(k)
    return f"S/N {m[1]}" if m else k


def _mapa_receptoras_anterior(semana: str) -> dict:
    """Mapa {receptora: local} da ultima semana congelada antes desta."""
    hist = _load_hist()
    prev = {}
    for wid in sorted(hist):
        if wid < semana and hist[wid].get("receptoras_locais"):
            prev = hist[wid]["receptoras_locais"]
    return prev


def _avisa_troca_de_fonte(rep: Report):
    """Rodar a MESMA semana em cima de arquivo diferente muda o número sem que
    nenhuma regra tenha mudado.

    O controle de plantel vive em cópias irmãs do mesmo mês — '..._AGO_26.xlsx' e
    '..._EDITAR OUTUBRO_..._AGO_26.xlsx' —, e a escolha é por mtime: quem salvou
    por último ganha. Em 04/09/2026 isso aconteceu no meio do fechamento: a cópia
    EDITAR OUTUBRO reproduzia a semana divulgada (24/24 no placar) e, depois de a
    Ana salvar a outra, a mesma semana passou a fechar com 6 saídas em vez de 8,
    sem NASDAQ e com 2 pendentes a menos — 16/24. Sem aviso, isso vira número
    publicado.
    """
    hist = _load_hist()
    ant = (hist.get(rep.semana_atual) or {}).get("fontes_caminhos") or {}
    if not ant:
        return
    mudou = [(r, ant[r], rep.fontes_caminhos.get(r))
             for r in ant if rep.fontes_caminhos.get(r) and rep.fontes_caminhos[r] != ant[r]]
    if mudou:
        print(f"  [fonte] ATENÇÃO: a semana {rep.semana_atual} já foi fechada com OUTRO "
              f"arquivo. Conferir qual é o certo ANTES de publicar:")
        for r, antes, agora in mudou:
            print(f"    - {r}: {antes}")
            print(f"      agora: {agora}")


def _cancelamentos_pendentes(rep: Report) -> list:
    """Cancelamento que a planilha registrou na cota mas não no cadastro.

    Ver scripts/_pg_cancelamentos.py: "VENDA CANCELADA" devolve a cota pra Pao
    Grande, e enquanto STATUS/CONDIÇÃO seguirem dizendo que o animal saiu, ele
    fica fora do headcount mesmo tendo voltado a ser nosso. Não dá pra corrigir
    daqui — o cadastro é do haras —, então isto vira aviso e tabela, todo
    fechamento, até a linha ser arrumada na origem.
    """
    src = _latest_no_plantel("*CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx", "controle mensal")
    wb = _load(src)
    L = PLANTEL_LAYOUT_MENSAL
    linhas = []
    for i, r in enumerate(wb["PLANTEL"].iter_rows(values_only=True), start=1):
        if i < L["linha1"] or r[L["nome"]] is None:
            continue
        linhas.append({
            "nome": _s(r[L["nome"]]), "status": _s(r[L["status"]]), "local": _s(r[L["local"]]),
            "condicao": _s(r[COL_MENSAL_CONDICAO]) if len(r) > COL_MENSAL_CONDICAO else None,
            "cota": r[COL_MENSAL_COTAS] if len(r) > COL_MENSAL_COTAS else None})
    log = []
    for i, r in enumerate(wb["MOVIMENTAÇÕES"].iter_rows(values_only=True), start=1):
        if i < 3 or r[2] is None or len(r) < 5:
            continue
        d = _dt(r[3])
        log.append({"produto": _s(r[2]), "data": d.isoformat() if d else None,
                    "ocorrencia": _s(r[4])})
    wb.close()
    pend = _cancel_pendencias(linhas, log, ate=rep.semana_fim)
    if pend:
        print(f"  [cancelamento] {len(pend)} animal(is) com venda cancelada e cota de volta, "
              f"mas cadastro ainda dizendo que saiu — FORA do headcount até a origem corrigir:")
        for x in pend:
            print(f"    - {x['animal']} (cota {x['cota']}, LOCAL {x['local']}, "
                  f"STATUS {x['status']}, cancelado em {x['cancelado_em']})")
    return pend


RX_RECEP_SN = re.compile(r"RECEPTORAS?\s+S\s*/\s*N\b")


def _refina_afeta_headcount(rep: Report):
    """Uma saída só mexe no headcount se o animal deixou de estar num LOCAL contado.

    Era decidido pela CLASSE do lançamento (SAIDA-SOCIO exceto receptora), regra de
    quando SOCIO/DOADO não contavam. Com o bucket SOCIO valendo, isso passou a
    contar como queda quem continua na conta: em 04/09/2026 a abertura saiu +0/-5
    com 8 lançamentos, enquanto a liberação diz -06 — e -06 é o certo.

    Quem manda é o retrato de agora, no controle mensal e no arquivo de receptoras:
      - animal: sai da conta se o LOCAL não é bucket de headcount OU o status não é
        de quem está aqui (QUANTICO, POTENTE, PAETE, PATRIMONIO e POTRA MORENA
        ficaram LOCAL='OUTROS' com status 'VENDIDO E ENTREGUE' -> saíram);
      - receptora: só é contada em PAO GRANDE e ARRENDAMENTO, então ir pro sócio a
        tira da conta (RECEPTORA 397 -> saiu), e ela nunca aparece no diff do
        roster, que é só do plantel;
      - OUSADO e ADRENALINA foram pro sócio mas seguem LOCAL='SOCIO'/'PLANTEL':
        trocaram de bucket, não saíram da conta.
    """
    src = _latest_no_plantel("*CONTROLE_DE_PLANTEL_PAO_GRANDE_*.xlsx", "controle mensal")
    wb = _load(src)
    L = PLANTEL_LAYOUT_MENSAL
    local_de, status_de = {}, {}
    for i, r in enumerate(wb["PLANTEL"].iter_rows(values_only=True), start=1):
        if i < L["linha1"] or r[L["nome"]] is None:
            continue
        k = _norm(_sem_cotista(_s(r[L["nome"]])))
        local_de.setdefault(k, _norm(_local_do_roster(r[L["local"]], r[L["status"]])))
        status_de.setdefault(k, _norm(r[L["status"]]))
    wb.close()
    rec_local = {}
    try:
        wb2 = _load(_latest_no_plantel("*PLANTEL ARRENDAMENTOS E RECEPTORAS.xlsx", "receptoras"))
        for i, r in enumerate(wb2["ANIMAIS"].iter_rows(values_only=True), start=1):
            if i < 4 or r[1] is None:
                continue
            rec_local.setdefault(_chave_recep_mov(_norm(r[1])), _norm(r[3]))
        wb2.close()
    except FileNotFoundError:
        pass

    def _fora_da_contagem(nome: str) -> bool:
        n = _norm(_sem_cotista(nome))
        if n.startswith("RECEPTORA"):
            loc = rec_local.get(_chave_recep_mov(n.replace("RECEPTORA ", "")), "")
            return loc not in RECEPTORAS_LOCAIS_ATIVOS
        loc, st = local_de.get(n), status_de.get(n)
        if loc is None:                      # sumiu do controle: saiu
            return True
        return loc not in HEADCOUNT_BUCKETS or not _status_conta(st)

    # Mexer no total é MUDAR DE ESTADO entre contado e não contado. Só "onde ele
    # está agora" não basta: o NASDAQ DA PAO GRANDE chegou do sócio em 01/09/2026
    # ("CHEGOU NO HARAS - ESTAVA NO SOCIO"), e ele já era headcount desde sempre —
    # estava no bucket SOCIO desde 02/09/2025. A chegada troca o bucket (SOCIO ->
    # FAZENDA PAO GRANDE), não soma +1, e também não é transferência interna, que é
    # só FPG <-> ARRENDAMENTO. Contando como entrada, a abertura saía +1/-6 numa
    # semana que é +0/-6.
    roster_ant = set()
    rec_ant = {_chave_recep_mov(_norm(k)): v
               for k, v in _mapa_receptoras_anterior(rep.semana_atual).items()}
    hist = _load_hist()
    for wid in sorted(hist):
        if wid < rep.semana_atual and hist[wid].get("roster"):
            roster_ant = {_norm(x) for x in _roster_congelado(rep.semana_atual)}

    def _era_contado(nome: str) -> bool:
        n = _norm(_sem_cotista(nome))
        if n.startswith("RECEPTORA"):
            return rec_ant.get(_chave_recep_mov(n.replace("RECEPTORA ", "")), "") in RECEPTORAS_LOCAIS_ATIVOS
        return n in roster_ant

    # Receptora SEM NÚMERO ('RECEPTORA S/N 1') não tem linha na planilha de receptoras
    # para conferir o LOCAL: vale o lado contado do próprio lançamento. Sem isto as 9
    # compradas da Estrela do Oriente (04/12/2026) entravam na lista com Δ +0.
    def _local_contado(loc) -> bool:
        loc = _norm(loc)
        return loc in RECEPTORAS_LOCAIS_ATIVOS or loc.startswith("ARRENDAMENTO")

    saidas = (rep.detalhe.get("saidas_diff") or []) + (rep.detalhe.get("saidas_plantel") or [])
    for e in saidas:
        nome = str(e.get("animal") or "")
        if RX_RECEP_SN.match(_norm(nome)):
            e["afeta_headcount"] = _local_contado(e.get("local_saida"))
            continue
        e["afeta_headcount"] = _era_contado(nome) and _fora_da_contagem(nome)
    for e in rep.detalhe.get("entradas_diff") or []:
        nome = str(e.get("animal") or "")
        if RX_RECEP_SN.match(_norm(nome)):
            e["afeta_headcount"] = _local_contado(e.get("local_entrada"))
            continue
        e["afeta_headcount"] = (not _era_contado(nome)) and not _fora_da_contagem(nome)
        if not e["afeta_headcount"] and not _fora_da_contagem(nome):
            e["trocou_de_bucket"] = True
    rep.saidas["saidas_no_headcount"] = sum(1 for x in saidas if x.get("afeta_headcount"))
    rep.saidas["entradas_no_headcount"] = sum(
        1 for x in (rep.detalhe.get("entradas_diff") or []) if x.get("afeta_headcount"))


# A OBS da saída vista pelo roster é o que interessa a quem recebe a atualização
# (contrato não assinado). Até 06/11/2026 levava "não consta o movimento da aba
# SAIDAS-ENTRADAS" — recado para o haras, que já sai no log do run e não diz nada no
# painel. O painel apaga esse texto das semanas congeladas (PGSemanalDashboard.py).


def _receptoras_que_chegaram(rep: Report, ja_lancadas: list) -> list:
    """Receptora que entrou na contagem e a aba SAIDAS-ENTRADAS não registrou.

    A 21 e a 1033 chegaram em 23/12/2026 do Haras Morada Nova para o arrendamento,
    prenhas de embrião comprado: estão na planilha de receptoras e no headcount, e a
    aba não tem linha delas. O total subia 3 com a abertura dizendo +1/−0.

    Só quando a aba não traz receptora nenhuma na semana: compra lançada lá vem como
    'RECEPTORA S/N 1', sem o número da planilha, e não dá para casar uma com a outra
    (as 9 da Estrela do Oriente, 04/12/2026, entrariam duas vezes)."""
    if any(_norm(e.get("animal")).startswith("RECEPTORA") for e in ja_lancadas):
        return []
    antes = {_chave_recep_mov(_norm(k)) for k in _mapa_receptoras_anterior(rep.semana_atual)}
    if not antes:
        return []
    info = _receptoras_info()
    out = []
    for r, local in sorted((rep.receptoras_locais or {}).items()):
        if _chave_recep_mov(_norm(r)) in antes:
            continue
        i = info.get(r) or {}
        out.append({
            "animal": f"RECEPTORA {r}",
            "classificacao": "ENTRADA-RECEPTORA",
            "data": None,
            "local_saida": None,
            "local_entrada": _s(local),
            "fonte": "receptoras",
            "afeta_headcount": True,
            "obs": " — ".join(x for x in (_s(i.get("embriao")), _s(i.get("obs"))) if x),
        })
    if out:
        print(f"  [entradas] {len(out)} receptora(s) nova(s) na contagem sem linha na "
              f"SAIDAS-ENTRADAS: " + ", ".join(e["animal"] for e in out))
    return out


def _entradas_lancadas_depois(semana: str) -> list:
    """ENTRADA com data de uma semana JÁ PUBLICADA que não saiu naquela publicação.

    O haras lança na aba SAIDAS-ENTRADAS depois do fechamento: as 9 receptoras da
    Estrela do Oriente têm data 27/11/2026, foram lançadas depois de a semana
    21–27/11 ser publicada e ficaram fora da janela seguinte (28/11–04/12) — a
    entrada sumia das duas semanas. Entra na semana em que apareceu. Compara contra
    as entradas publicadas como multiconjunto (animal, data, origem): 'RECEPTORA S/N 1'
    se repete no mesmo dia e na mesma origem."""
    from collections import Counter
    publicadas = Counter()
    for wid, snap in _load_hist().items():
        if not _is_iso(wid) or wid >= semana:
            continue
        for x in (snap.get("detalhe") or {}).get("entradas") or []:
            publicadas[(_norm(x.get("animal")), x.get("data"), _norm(x.get("local_saida")))] += 1
    out = []
    for e in _ENTRADAS_ANTES:
        k = (_norm(e["animal"]), e["data"], _norm(e["local_saida"]))
        if publicadas[k] > 0:
            publicadas[k] -= 1
            continue
        out.append(e)
    if out:
        print(f"  [entradas] {len(out)} lançada(s) depois do fechamento da semana delas, "
              f"contadas nesta: " + "; ".join(f"{e['animal']} ({e['data']}, "
                                               f"{e['local_saida']})" for e in out))
    return out


def _saidas_anteriores(semana: str) -> dict:
    """{animal: semana} de quem já saiu num fechamento ANTERIOR a `semana`.

    Lê a lista publicada nos snapshots congelados — é o que o painel já mostrou como
    saída. A semana que está sendo refeita não entra, senão rodar duas vezes o mesmo
    fechamento tiraria da lista as saídas dele próprio."""
    out = {}
    for wid, snap in sorted(_load_hist().items()):
        if not _is_iso(wid) or wid >= semana:
            continue
        det = snap.get("detalhe") or {}
        # saídas_plantel também: quem deixou o plantel estando no sócio não pode
        # voltar como saída física quando o haras lançar a venda na aba depois
        for x in (det.get("saidas") or []) + (det.get("saidas_plantel") or []):
            nome = _norm(x.get("animal"))
            if nome:
                out.setdefault(nome, wid)
    return out


def _data_na_janela(rep: Report, linha: dict) -> str | None:
    """Data de condição do roster, só se ela for desta semana.

    As colunas de condição guardam o evento anterior do animal — 'SAIU DO HARAS' de
    2024, 'ENTREGAR' combinado em agosto — e nenhuma delas é a data da saída que o
    fechamento está publicando. Fora da janela, vazio."""
    d = linha.get("condicao_final_data") or linha.get("condicao_data")
    return d if (d and rep.semana_inicio <= d <= rep.semana_fim) else None


def _saidas_por_mudanca_de_local(rep: Report, ja_lancadas: list) -> list:
    """Saída que o ROSTER mostra e a aba SAIDAS-ENTRADAS não registrou.

    Compara o LOCAL de cada animal com o do arquivo de linhas da semana anterior.
    Sair da propriedade para SOCIO é saída; o resto não entra aqui — transferência
    entre FAZENDA e ARRENDAMENTO é interna, e doação para MATO GROSSO não é saída
    (31/08/2026: 14 doações, ninguém mudou de lugar).

    Só complementa: quem já tem lançamento na aba fica com o lançamento, para o mesmo
    animal não ser contado duas vezes."""
    ant = _arquivo_anterior(rep.semana_atual).get("roster") or []
    if not ant:
        return []
    antes = {_norm(l.get("nome")): _norm(l.get("local")) for l in ant}
    lancados = {_norm(e.get("animal")) for e in ja_lancadas}
    novas = []
    for linha in _LINHAS_BRUTAS.get("roster") or []:
        nome, local = _norm(linha.get("nome")), _norm(linha.get("local"))
        origem = antes.get(nome)
        if not origem or nome in lancados:
            continue
        if origem in LOCAIS_NA_PROPRIEDADE and local == "SOCIO":
            # DATA: primeiro o lançamento da aba, mesmo fora da janela — a GABRIELA
            # ELFAR está lá com 17/08/2026 (PAO GRANDE -> HARAS RESSACA) e só mudou de
            # LOCAL nesta semana. A coluna de condição do roster é o segundo recurso, e
            # só quando cai dentro da janela: o 'ENTREGAR 07/08/2026' dela é a data em
            # que a entrega foi combinada, não a da saída.
            lanc = _LANCAMENTOS_SAIDA.get(nome) or {}
            data = lanc.get("data") or _data_na_janela(rep, linha)
            novas.append({
                "animal": _s(linha.get("nome")),
                "classificacao": _s(lanc.get("classificacao")) or "SAIDA-SOCIO",
                "data": data,
                # MESMOS campos do lançamento da aba (local_saida/local_entrada): a
                # tabela monta as colunas pelo formato de quem veio da aba, e `de`/
                # `para` não apareciam — a linha da GABRIELA ELFAR saía com os dois
                # locais em branco mesmo tendo origem e destino conhecidos.
                "local_saida": _s(lanc.get("local_saida")) or _s(origem),
                "local_entrada": (_s(lanc.get("local_entrada"))
                                  or _s(linha.get("local_final")) or _s(local)),
                "fonte": "roster",
                # continua na contagem: mudou de bucket, não saiu do headcount
                "afeta_headcount": False,
                "obs": _contrato_pendente(linha.get("nome"), linha.get("obs")),
            })

    # SAIU DO ROSTER por entrega/baixa: some da contagem sem passar pela aba. Em
    # 18/09/2026 a MELISSA DA PAO GRANDE virou 'VENDIDO E ENTREGUE' e o headcount caiu
    # de 186 para 185 com o movimento dizendo +0/-0 — o Δ não fechava e a saída não
    # aparecia em lugar nenhum. Esta, ao contrário da que vai pro sócio, SAI da
    # contagem (afeta_headcount=True).
    agora = {_norm(l.get("nome")) for l in (_LINHAS_BRUTAS.get("roster") or [])}
    # Pelo nome SEM cotista, que é como o roster (e `antes`) guarda. A descartada
    # vem com o nome cru: MESTRE DA PAO GRANDE (23/10/2026) tem duas linhas,
    # '(CARLA)' e '(EDUARDO)', nenhuma casava com 'MESTRE DA PAO GRANDE' e a saída
    # dele do plantel sumia do Δ — a abertura saiu -1 numa semana de -3.
    descartadas = {}
    for l in _LINHAS_BRUTAS.get("roster_descartadas") or []:
        k = _norm(_sem_cotista(l.get("nome")))
        if k not in descartadas or l.get("motivo") == "status fora do plantel":
            descartadas[k] = l
    for nome in sorted(set(antes) - agora - lancados):
        linha = descartadas.get(nome)
        if not linha or linha.get("motivo") != "status fora do plantel":
            continue      # sumiço sem causa na planilha continua virando aviso
        # SAI DO PLANTEL, LOGO É SAÍDA (regra do Arthur, 18/09/2026). A MELISSA DA PAO
        # GRANDE já estava no sócio antes da venda — a mudança de LOCAL foi antes de as
        # saídas serem registradas assim —, então o movimento que interessa é este: ela
        # deixou a contagem agora. Cheguei a tirá-la da lista por estar fora da
        # propriedade e isso é o contrário do que a regra diz.
        # Quem JÁ ESTAVA NO SÓCIO não sai fisicamente agora — saiu quando foi pro
        # sócio. Zerar a cota tira o animal do plantel (Δ do headcount), mas não é
        # 'Saída na semana' (decisão de 23/10/2026: MESTRE e PILAR DA PAO GRANDE,
        # vendidos ao sócio que já estava com eles; a saída física foi só o
        # PATRIARCA). Isso substitui, para a lista física, a leitura da MELISSA acima.
        so_plantel = antes.get(nome) == "SOCIO"
        novas.append({
            "animal": _sem_cotista(linha.get("nome")),
            "classificacao": f'SAIDA-{_norm(linha.get("status")) or "BAIXA"}',
            # DATA: só o lançamento da aba, ou a condição do roster quando ela cai
            # DENTRO da janela. A coluna de condição da MELISSA diz 'SAIU DO HARAS
            # 17/11/2024', que é quando ela foi pro sócio — outro evento. O que a tirou
            # do PLANTEL foi a entrega, agora, e essa data não está lançada: melhor
            # vazio, com o aviso pedindo o lançamento, do que uma data de 2024.
            # Sem lançamento e sem condição desta semana, a data é a do FECHAMENTO: foi
            # nesta semana que o animal deixou o plantel, é o que se sabe. A MELISSA DA
            # PAO GRANDE entra assim, com a saída de hoje, e o aviso segue pedindo o
            # lançamento na aba para a data real substituir esta.
            "data": ((_LANCAMENTOS_SAIDA.get(nome) or {}).get("data")
                     or _data_na_janela(rep, linha) or rep.semana_fim),
            "local_saida": _s(antes.get(nome)),
            "local_entrada": _s(linha.get("local_final")) or _s(linha.get("local")),
            "fonte": "roster",
            "afeta_headcount": True,
            "so_plantel": so_plantel,
            "obs": _contrato_pendente(linha.get("nome"), linha.get("obs")),
        })
    if novas:
        print(f"  [saídas] {len(novas)} saída(s) vistas só pelo roster — a aba "
              f"SAIDAS-ENTRADAS não foi preenchida para elas:")
        for n in novas:
            if n.get("so_plantel"):
                print(f"    - {n['animal']}: {n['classificacao']} (já estava no sócio: "
                      f"sai do plantel, não é saída física)")
            elif n["afeta_headcount"]:
                print(f"    - {n['animal']}: {n['classificacao']} (sai da contagem)")
            else:
                print(f"    - {n['animal']}: {n['local_saida']} -> "
                      f"{n['local_entrada']} (muda de bucket, segue contado)")
        # data do fechamento = não havia data na fonte; a real ainda tem de ser lançada
        sem_data = [n["animal"] for n in novas if n.get("data") == rep.semana_fim
                    and _norm(n["animal"]) not in _LANCAMENTOS_SAIDA]
        if sem_data:
            print(f"  [saídas] {len(sem_data)} sem DATA na fonte — publicada a data do "
                  f"fechamento; pedir o lançamento na aba SAIDAS-ENTRADAS: "
                  + "; ".join(sem_data))
    return novas


def _compute_movimento(rep: Report):
    """Saídas/entradas na semana.

    Ordem de preferência:
      1. aba SAIDAS-ENTRADAS do controle mensal, classificada — entrada = nascimento
         ou compra, saída = venda ou morte. É a fonte oficial quando o haras preencher.
      2. diff da POPULAÇÃO CONTADA vs o snapshot anterior.
      3. bootstrap do relatório oficial em Word, na primeira captura.

    O diff era só do roster do plantel e por isso vivia dando 0: o plantel (aba
    PLANTEL) não mexe quando a movimentação é de receptora. Em 07/08/2026 a única
    saída da semana foi a receptora 309 indo pro sócio — diff de roster: 0; diff da
    população contada: 1 saída, 0 entradas, que é o '+00 / -01' do relatório e fecha
    com o Δ do headcount (204 -> 203).
    """
    if rep.saidas_planilha:
        ent, sai = rep.saidas_planilha["ENTRADA"], rep.saidas_planilha["SAIDA"]
        # entrada lançada depois do fechamento da semana dela (ver a função)
        ent = ent + _entradas_lancadas_depois(rep.semana_atual)
        ent = ent + _receptoras_que_chegaram(rep, ent)
        # A aba SAIDAS-ENTRADAS registra a VENDA quando ela é fechada, não quando o
        # animal fisicamente sai — e o STATUS PLANTEL pode continuar 'VENDIDO
        # PENDENTE SAIDA' depois disso. Achado em 28/08/2026: INUSITADA DA PAO GRANDE
        # tinha SAIDA-VENDA lançada nesta semana E status ainda pendente — contada
        # como saída E como pendente ao mesmo tempo. O relatório oficial só conta
        # como saída quando ela DE FATO sai (03 saídas, não 04) — então quem ainda
        # está pendente sai da conta de saídas e fica só na de pendentes.
        pendentes_nomes = {_norm(p["nome"]) for p in rep.detalhe.get("terceiros_propriedade") or []}
        sai_pendente = [e for e in sai if _norm(e.get("animal")) in pendentes_nomes]
        if sai_pendente:
            print(f"  [saídas] {len(sai_pendente)} lançamento(s) de venda com STATUS "
                  f"ainda 'VENDIDO PENDENTE SAIDA' — venda fechada mas animal não "
                  f"saiu de fato, fora da conta de saídas: "
                  + "; ".join(e["animal"] for e in sai_pendente))
            sai = [e for e in sai if _norm(e.get("animal")) not in pendentes_nomes]
        # Doação NÃO é saída: em 31/08/2026 entrou um lote de 14 doações pro Mato
        # Grosso e nenhum daqueles animais mudou de lugar — trocou a titularidade e
        # zerou a cota, e 8 deles seguem com LOCAL='SOCIO', contados no headcount
        # (ver STATUS_NO_PLANTEL). Contar como saída punha 15 saídas na semana onde
        # a fonte oficial registra 7.
        # FALLBACK: saída que o ROSTER mostra e a aba não registrou. O relatório de
        # 18/09/2026 publica 'Saídas na semana: 02' — GABRIELA ELFAR e ORFEU MH2 DA
        # PAO GRANDE, os dois pro sócio — e a aba SAIDAS-ENTRADAS não tem nenhuma das
        # duas linhas; o roster tem, as duas trocaram FAZENDA PAO GRANDE por SOCIO.
        # Ficar em 0 porque ninguém preencheu a aba é perder movimentação que a fonte
        # mostra. Elas entram marcadas com a origem, e a falta do lançamento vira
        # aviso em vez de sumir.
        sai = sai + _saidas_por_mudanca_de_local(rep, sai)
        # Saída DO PLANTEL de quem já estava no sócio: conta no Δ do headcount e fica
        # fora de 'Saídas na semana', que é a saída física. Também fica fora do filtro
        # de repetidas abaixo: estar no roster da semana anterior já prova que o animal
        # ainda era contado. A PILAR DA PAO GRANDE foi publicada como saída em agosto
        # (ida pro sócio, trocou de bucket e seguiu contada) e o filtro a barrava em
        # 23/10/2026, quando ela de fato deixou o plantel.
        do_plantel = [x for x in sai if x.get("so_plantel")]
        sai = [x for x in sai if not x.get("so_plantel")]
        # Saída não se repete. A MELISSA DA PAO GRANDE deixou o plantel no fechamento
        # de 18/09/2026 (virou 'VENDIDO E ENTREGUE' e saiu pela regra do roster) e o
        # lançamento oficial dela na aba veio com data de 25/09 — ela entrava de novo
        # na lista, com 6 saídas numa semana de Δ −5. Quem já foi publicado como
        # saída num fechamento anterior fica fora, com aviso.
        ja_sairam = _saidas_anteriores(rep.semana_atual)
        repetidas = [x for x in sai if _norm(x.get("animal")) in ja_sairam]
        if repetidas:
            print(f"  [saídas] {len(repetidas)} já contada(s) como saída em fechamento "
                  f"anterior, fora da lista: " + "; ".join(
                      f"{x['animal']} (em {ja_sairam[_norm(x['animal'])]})" for x in repetidas))
            sai = [x for x in sai if _norm(x.get("animal")) not in ja_sairam]
        rep.saidas["saidas_semana"] = len(sai)
        rep.saidas["entradas_semana"] = len(ent)
        rep.saidas["fonte"] = "SAIDAS-ENTRADAS"
        # O Δ do headcount só pode ser conferido contra quem entra/sai da CONTAGEM:
        # saída pro sócio deixa a fazenda e continua contada (ver CLASSIF_FORA_DO_DELTA).
        rep.saidas["saidas_no_headcount"] = sum(
            1 for x in sai + do_plantel if x.get("afeta_headcount"))
        rep.saidas["entradas_no_headcount"] = sum(1 for x in ent if x.get("afeta_headcount"))
        rep.detalhe["saidas_diff"] = sai
        rep.detalhe["saidas_plantel"] = do_plantel
        rep.detalhe["entradas_diff"] = ent
        _refina_afeta_headcount(rep)
        return

    rep.populacao = _populacao_contada(rep.roster, rep.receptoras_locais)
    hist = _load_hist()
    prev_pop = None
    for wid in sorted(hist):
        if wid < rep.semana_atual and hist[wid].get("populacao"):
            prev_pop = hist[wid]["populacao"]
    if prev_pop is None:
        # Bootstrap: nenhuma semana anterior guardou a população (campo novo). Monta a
        # anterior com o roster daquele snapshot + o arquivo de receptoras anterior.
        prev_snap = None
        for wid in sorted(hist):
            if wid < rep.semana_atual and hist[wid].get("roster"):
                prev_snap = hist[wid]
        anteriores = _receptoras_arquivos()[1:]
        if prev_snap and anteriores:
            prev_pop = _populacao_contada(prev_snap["roster"],
                                          _receptoras_locais(anteriores[0]))
            print(f"  [saídas/entradas] primeira semana com população guardada: "
                  f"receptoras da semana anterior vindas de {anteriores[0].name}")

    cur = set(rep.populacao)
    if prev_pop and cur:
        rep.saidas["fonte"] = "diff_populacao"
        prev = set(prev_pop)
        saidas = sorted(prev - cur)
        entradas = sorted(cur - prev)
        rep.saidas["saidas_semana"] = len(saidas)
        rep.saidas["entradas_semana"] = len(entradas)
        # nome sozinho não diz nada — receptora é número ("309"). Anexa o que ela é,
        # de onde saiu, pra onde foi e a observação da planilha.
        info_atual = _receptoras_info()
        info_ant = _receptoras_info(_receptoras_arquivos()[1]) if len(_receptoras_arquivos()) > 1 else {}
        rep.detalhe["saidas_diff"] = [_descreve_mov(n, info_ant, info_atual) for n in saidas]
        rep.detalhe["entradas_diff"] = [_descreve_mov(n, info_ant, info_atual) for n in entradas]
    else:
        # BOOTSTRAP: 1ª captura, sem semana anterior p/ diff → semeia do relatório oficial
        dx = (rep.docx_ref or {}).get(rep.semana_atual, {}).get("saidas", {})
        rep.saidas["saidas_semana"] = dx.get("saidas_semana")
        rep.saidas["entradas_semana"] = dx.get("entradas")
        rep.saidas["fonte"] = "docx"
        rep.saidas["_seed"] = "docx" if dx else None
    _conferir_delta(rep)


# receptora -> a LINHA do embrião na aba ESTAÇÃO, confirmada ou não. A prenhez que
# aparece só na planilha de receptoras tem linha aqui (faltou o diagnóstico, não a
# linha), e é daqui que saem doadora × garanhão, cota, sócio e IA para ela ser
# publicada no MESMO formato das outras — ver _confirmados_por_receptora.
_EMBRIAO_POR_RECEP: dict = {}

# receptora -> "50% FULANO", montado em build_producao a partir da ESTACAO DE MONTA
_SOCIO_POR_RECEP: dict = {}
# receptora -> "50% FULANO" pela coluna NOME SOCIO do roster mensal (fonte primária:
# todo potro nascido entra no roster, mesmo antes de a parição ir para a estação)
_SOCIO_ROSTER: dict = {}
# receptora -> (safra, data_ia) do embrião confirmado com parição PENDENTE, em
# qualquer safra. Montado em build_producao, lido por _paricoes_do_roster para
# saber a que estação pertence o potro que só o roster conhece.
_SAFRA_PARICAO_PENDENTE: dict = {}


def _limpa_socio(v) -> str | None:
    """'50% ELIANE ANDRADE/vendido' -> '50% ELIANE ANDRADE'.

    O sufixo '/vendido' e marca de controle da planilha, nao parte do nome."""
    t = _s(v)
    if not t:
        return None
    t = re.sub(r"\s*/\s*vendid[oa]\s*$", "", t, flags=re.IGNORECASE).strip()
    return t or None


# CONTROLE_DE_PLANTEL mensal, aba PLANTEL: 'NOME SOCIO' ('50% RENATA CAZZANI DE
# CARVALHO'). Fora do PLANTEL_LAYOUT_MENSAL de proposito — só as parições usam.
COL_MENSAL_NOME_SOCIO = 17

# Dado que NENHUMA planilha tem. Entra no snapshot e aparece na auditoria como o
# que é: input humano. O doadoras_ciclando mora desde 30/09/2026 na tabela
# semanal_manual do Supabase, que o dashboard do hub grava; este arquivo segue
# com o confirmado_placeholder e como reserva do ciclando se o banco não responder.
MANUAL = BASE_DIR / "_cache" / "semanal_manual.json"


def _manual(semana: str) -> dict:
    """Campos manuais só da semana, sem herdar: o confirmado_placeholder, e o
    doadoras_ciclando quando o banco não responde (ver _manual_vigente)."""
    if not MANUAL.exists():
        return {}
    try:
        return (json.loads(MANUAL.read_text(encoding="utf-8")) or {}).get(semana) or {}
    except Exception as exc:
        print(f"  [manual] {MANUAL.name} ilegível ({exc!r}) — campos manuais vazios")
        return {}


PARICOES_EXTRA = BASE_DIR / "_cache" / "paricoes_extra.json"
# assinatura de nome de produto no roster: "... RECEP 309", "MACHO ... RECEP 258"
RE_PRODUTO = re.compile(r"RECEP\w*\s*([A-Z0-9]+)\s*$")


# Arquivo das LINHAS das fontes, uma pasta por semana. FICA FORA do
# semanal_snapshots.json de proposito: aquele JSON e embutido no dashboard, e linha a
# linha ele pesaria centenas de KB por semana. Aqui e so historico consultavel.
FONTES_DIR = BASE_DIR / "_cache" / "fontes"
# As linhas brutas ficam AQUI, nao em rep.detalhe: o semanal_data.json e embutido
# inteiro no dashboard, e linha a linha engordaria o HTML sem servir a ninguem lendo.
_LINHAS_BRUTAS: dict = {}


def _arquivar_linhas(rep: Report):
    """Congela as linhas lidas nesta semana: sem isso, linha apagada na origem leva a
    informacao embora — foi assim que a cota das parições de 21/08/2026 se perdeu."""
    FONTES_DIR.mkdir(parents=True, exist_ok=True)
    dados = {
        "semana": rep.semana_atual,
        "fontes": dict(rep.fontes),
        "grupo_embrioes": _LINHAS_BRUTAS.get("grupo") or [],
        "receptoras": [{"animal": k, **v} for k, v in sorted(_receptoras_info().items())],
        "roster": _LINHAS_BRUTAS.get("roster") or [],
        "pendentes_saida": rep.detalhe.get("pendentes_saida") or [],
        "terceiros_de_terceiro": rep.detalhe.get("terceiros_propriedade") or [],
    }
    alvo = FONTES_DIR / f"{rep.semana_atual}.json"
    if not _grava_estado(alvo, dados, indent=1):
        return
    n = sum(len(v) for v in dados.values() if isinstance(v, list))
    print(f"  [fontes] {n} linhas arquivadas em _cache/fontes/{alvo.name}")


def _linhas_da_semana(wid: str) -> dict:
    f = FONTES_DIR / f"{wid}.json"
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _arquivo_anterior(semana: str) -> dict:
    """Ultimo arquivo de linhas antes desta semana."""
    if not FONTES_DIR.exists():
        return {}
    ant = sorted(f.stem for f in FONTES_DIR.glob("*.json") if f.stem < semana)
    return _linhas_da_semana(ant[-1]) if ant else {}


ACUMULADO_PISO = BASE_DIR / "_cache" / "acumulado_piso.json"


def _acumulado_nunca_cai(rep: Report):
    """O acumulado da estacao e um agregador: soma ocorrencias ate o fim da estacao e
    nao volta atras. A formula 'vivos no grupo + parições' e derivada, e por isso fragil
    — linha apagada na origem sem parição lançada fazia o numero CAIR (61 -> 60 em
    21/08/2026). Guardamos o maior valor ja visto na safra e usamos como piso, avisando
    quando a derivacao vem abaixo dele."""
    ac = rep.producao.get("acumulado_estacao")
    if ac is None:
        return
    piso = {}
    if ACUMULADO_PISO.exists():
        try:
            piso = json.loads(ACUMULADO_PISO.read_text(encoding="utf-8"))
        except Exception:
            piso = {}
    ant = piso.get(SAFRA_ATUAL)
    if ant is not None and ac < ant:
        print(f"  [acumulado] a derivacao deu {ac}, abaixo do maior valor ja registrado "
              f"na safra ({ant}). Acumulado nao cai — publicando {ant} e mantendo a "
              f"diferenca visivel. Alguma linha saiu da planilha do grupo sem parição "
              f"nem aborto lançado.")
        rep.producao["acumulado_estacao_derivado"] = ac
        rep.producao["acumulado_estacao"] = ant
        ac = ant
    if ant is not None and ac > ant:
        # Subida de piso fica registrada: em 04/09/2026 o piso da safra 26/27 foi
        # gravado como 2 numa rodada intermediária (fonte trocando de cópia no meio
        # do fechamento) e passou a publicar 2 contra 1 da derivação e da liberação,
        # sem nada no log explicando de onde vinha.
        print(f"  [acumulado] piso da safra {SAFRA_ATUAL} subiu de {ant} para {ac}")
    if ant is None or ac > ant:
        piso[SAFRA_ATUAL] = ac
        _grava_estado(ACUMULADO_PISO, piso)


def _produto_do_roster(nome: str) -> str:
    """'MACHO FACEIRA MAPEJO X IMPERIO SAPECADO RECEP 258' -> 'Macho — Faceira
    Mapejo × Imperio Sapecado'. O roster grava em caixa alta com a receptora
    colada; a tabela do dashboard mostra lado a lado com os que vem da ESTACAO,
    entao o formato tem de ser o mesmo."""
    t = re.sub(r"\s+RECEP\w*\s*[A-Z0-9]+\s*$", "", _norm(nome)).strip()
    sexo = ""
    for pref, rot in (("FEMEA", "Fêmea"), ("FEMA", "Fêmea"), ("MACHO", "Macho"),
                      ("POTRA", "Fêmea"), ("POTRO", "Macho")):
        if t.startswith(pref + " "):
            sexo, t = rot, t[len(pref) + 1:]
            break
    t = t.title().replace(" X ", " × ").replace(" Da ", " da ").replace(" De ", " de ")
    return f"{sexo} — {t}" if sexo else t


def _safra_da_paricao(receptora) -> str | None:
    """A que estação pertence o potro que só o roster conhece: a safra do EMBRIÃO
    correspondente na aba ESTAÇÃO, casado pela receptora.

    Devolve None quando a ESTAÇÃO não tem embrião pendente naquela receptora — e
    None aqui quer dizer "não sei", nunca "é da safra vigente". A diferença importa
    na reavaliação do registro em disco: parição antiga cuja linha já foi lançada
    sai do mapa, e tratá-la como desconhecida é o que a impede de ser promovida
    para a safra corrente."""
    achado = _SAFRA_PARICAO_PENDENTE.get(_norm(receptora)) if receptora else None
    return achado[0] if achado else None


def _paricoes_do_roster(rep: Report):
    """Parição que o roster conhece e a aba ESTAÇÃO não.

    O roster é prova de que o potro nasceu: ele entra lá com nome de produto. A aba
    ESTAÇÃO é a fonte oficial, mas só vê o que passou pela estação de monta — em
    21/08/2026 nasceram DOIS potros e só um tinha parição lançada. O que faltava
    derrubava DUAS linhas de uma vez, porque o acumulado é 'vivos no grupo + parições':
    a planilha do grupo já tinha apagado a linha do embrião (ele pariu), mas sem
    parição correspondente o número não voltava. Resultado: nascimentos 1 em vez de 2
    E acumulado 60 em vez de 61, pela mesma causa.

    O registro é CUMULATIVO em disco. Se contasse só os novos da semana, o acumulado
    subiria nesta semana e cairia na próxima, quando o potro deixa de ser novidade no
    roster.
    """
    # NOME SOCIO do roster mensal manda: e a coluna que o relatorio copia, e cobre
    # tambem o potro cuja paricao ainda nao foi lancada na estacao (recep 258).
    for row in rep.detalhe.get("nascimentos_semana") or []:
        do_roster = _SOCIO_ROSTER.get(_norm(row.get("receptora")))
        if do_roster:
            row["socio"] = do_roster

    hist = _load_hist()
    prev = None
    for wid in sorted(hist):
        if wid < rep.semana_atual and hist[wid].get("roster"):
            prev = _roster_congelado(rep.semana_atual)
    reg = {}
    if PARICOES_EXTRA.exists():
        try:
            bruto = json.loads(PARICOES_EXTRA.read_text(encoding="utf-8"))
        except Exception:
            bruto = {}
        # Chave normalizada com as regras de HOJE, e a entrada mais ANTIGA vence.
        # O registro é cumulativo em disco, então mexer na normalização do nome
        # fazia o MESMO potro entrar duas vezes: em 04/09/2026 o 'MACHO ...
        # (EDUARDO) 17/08/2024 RECEP 46', gravado em 28/08 na safra 25/26,
        # reapareceu como 'MACHO ... 17/08/2024 RECEP 46' depois da correção do
        # cotista no meio do nome — virou parição da safra 26/27 e somou +1 no
        # acumulado, que o piso travou em 2 contra 1 divulgado.
        for k, v in sorted(bruto.items(), key=lambda kv: kv[1].get("semana") or ""):
            reg.setdefault(_sem_cotista(k), v)
    # Parição registrada NESTA semana cujo produto voltou a EMBRIAO no roster: o
    # lançamento foi desfeito antes do fechamento. Em 19/11/2026 o haras pôs a data
    # da potra na JAVA x IMPERIO RECEP 544 e, uma hora depois, passou para a JAVA x
    # FAVORITO RECEP 485 — a 544 não nasceu. Sem isto o registro (cumulativo) a
    # mantinha como nascimento da semana. Semana já fechada não é tocada.
    voltou_a_embriao = {_sem_cotista(d.get("nome"))
                        for d in (_LINHAS_BRUTAS.get("roster_descartadas") or [])
                        if _norm(d.get("categoria")) == "EMBRIAO"}
    desfeitas = [k for k, v in reg.items()
                 if v.get("semana") == rep.semana_atual and k in voltou_a_embriao]
    for k in desfeitas:
        print(f"  [nascimentos] parição desfeita na semana (voltou a EMBRIAO): {k}")
        reg.pop(k)
    if desfeitas and not (prev and rep.roster):
        _grava_estado(PARICOES_EXTRA, reg)
    if prev and rep.roster:
        # receptoras das parições que a ESTAÇÃO já entregou — evita contar duas vezes
        na_estacao = {_norm(e.get("receptora")) for e in rep.detalhe.get("nascimentos_semana", [])}
        for nome in sorted(set(rep.roster) - set(prev)):
            m = RE_PRODUTO.search(_norm(nome))
            if not m or m.group(1) in na_estacao or nome in reg:
                continue
            reg[nome] = {"receptora": m.group(1), "semana": rep.semana_atual,
                         "safra": _safra_da_paricao(m.group(1))
                                  or _safra_pela_gestacao(rep.semana_atual)}
        # A safra de quem JÁ estava no registro também é reavaliada: o carimbo
        # antigo era sempre a safra do calendário, e o registro é cumulativo — sem
        # isto o erro de uma semana fica em disco para sempre, inflando o acumulado
        # de toda semana seguinte.
        for k, v in reg.items():
            certa = (_safra_da_paricao(v.get("receptora"))
                     or _safra_pela_gestacao(v.get("semana") or rep.semana_atual))
            if certa and v.get("safra") != certa:
                print(f"  [nascimentos] parição de {k} estava na safra "
                      f"{v.get('safra')} e o embrião é da {certa} — corrigido")
                v["safra"] = certa
        _grava_estado(PARICOES_EXTRA, reg)

    # Parição desta semana é nascimento desta semana em qualquer estação — o
    # acumulado é que é por safra. Por isso `desta` sai de `reg`, não de `da_safra`:
    # potro da safra passada que nasce agora tem de aparecer em "Nascimentos".
    desta = [k for k, v in reg.items() if v["semana"] == rep.semana_atual]

    # O acumulado da estação só se move com EMBRIÃO CONFIRMADO NOVO (regra do Arthur,
    # 17/09/2026). Parição não é confirmação: o embrião que pariu já entrou na conta
    # quando foi confirmado, e a aba ESTAÇÃO não apaga a linha. Então a parição que o
    # roster entrega só soma no caso que criou esta função — embrião que a ESTAÇÃO
    # não conhece, em 21/08/2026. Se a receptora casa com linha confirmada lá, ele já
    # está contado e somar é contar duas vezes.
    ja_na_estacao = [k for k, v in reg.items() if v.get("safra") == SAFRA_ATUAL
                     and _SAFRA_PARICAO_PENDENTE.get(_norm(v.get("receptora")))]
    if ja_na_estacao:
        print(f"  [acumulado] {len(ja_na_estacao)} parição(ões) do roster fora do "
              f"acumulado: o embrião já está confirmado na aba ESTAÇÃO e contado lá:")
        for k in ja_na_estacao:
            print(f"    - {k}")
    da_safra = {k: v for k, v in reg.items()
                if v.get("safra") == SAFRA_ATUAL and k not in set(ja_na_estacao)}
    if not da_safra and not desta:
        return
    rep.producao["acumulado_estacao"] = (rep.producao.get("acumulado_estacao") or 0) + len(da_safra)
    rep.producao["acumulado_paricoes_so_no_roster"] = len(da_safra)

    # FATIA: a cota do embrião vive na planilha do grupo e vai embora quando a linha é
    # apagada na parição. O arquivo de linhas da semana anterior ainda tem — é o que
    # permite fechar o split PG/sócio/vendido em vez de deixá-lo abaixo do acumulado.
    ant = _arquivo_anterior(rep.semana_atual).get("grupo_embrioes") or []
    por_recep = {_norm(l.get("receptora")): l for l in ant}
    split = rep.producao.get("acumulado_estacao_split") or {}
    sem_fatia = []
    for k, v in da_safra.items():
        linha = por_recep.get(_norm(v.get("receptora")))
        if linha and linha.get("fatia"):
            split[linha["fatia"]] = split.get(linha["fatia"], 0) + 1
            v["fatia"] = linha["fatia"]
            v["cota"] = linha.get("cota")
        else:
            sem_fatia.append(k)
    rep.producao["acumulado_estacao_split"] = split
    if sem_fatia:
        print(f"  [nascimentos] fatia nao recuperada para {len(sem_fatia)} parição(ões) "
              f"— o split fica abaixo do acumulado. Sem arquivo de linhas da semana "
              f"anterior nao ha de onde tirar a cota:")
        for k in sem_fatia:
            print(f"    - {k}")
    if desta:
        # `desta` são as parições registradas nesta semana, de QUALQUER safra: um
        # potro concebido na estação passada que nasce agora é nascimento desta
        # semana, mesmo sem tocar no acumulado da safra corrente. Por isso as linhas
        # abaixo leem `reg`, e não `da_safra`.
        def _socio_da_recep(rec):
            r = _norm(rec)
            if r in _SOCIO_ROSTER:
                return _SOCIO_ROSTER[r]
            if r in _SOCIO_POR_RECEP:
                return _SOCIO_POR_RECEP[r]
            linha = por_recep.get(r) or {}
            return _limpa_socio(linha.get("socio"))

        sem_socio = [k for k in desta if not _socio_da_recep(reg[k]["receptora"])]
        if sem_socio:
            print(f"  [nascimentos] sem sócio na estação nem no arquivo do grupo "
                  f"({len(sem_socio)}) — o relatório publica esse nome, aqui fica vazio:")
            for k in sem_socio:
                print(f"    - {k} (recep {reg[k]['receptora']})")
        rep.detalhe["nascimentos_so_roster"] = [
            {"produto": _produto_do_roster(k), "receptora": reg[k]["receptora"],
             "socio": _socio_da_recep(reg[k]["receptora"]),
             "origem": "roster"} for k in desta]

        # O potro desta lista deveria já estar em `nascimentos_semana`, que sai da
        # coluna NASCIMENTO do roster. Quando ela vem VAZIA, não está: em 17/09/2026
        # as duas parições (recep 453 e 440) entraram no roster sem data, somaram no
        # acumulado da safra e o card "Nascimentos na semana" publicou 0. Parição
        # contada de um lado e invisível do outro é o pior dos dois mundos — entra
        # aqui, com a origem marcada, em vez de sumir calada.
        ja_publicadas = {_norm(n.get("receptora"))
                         for n in (rep.detalhe.get("nascimentos_semana") or [])}
        por_nome = {l.get("nome"): l for l in (_LINHAS_BRUTAS.get("roster") or [])}
        fora_da_janela = [k for k in desta if _norm(reg[k]["receptora"]) not in ja_publicadas]
        # Data ANTES da janela = nasceu numa semana passada e só entrou no roster
        # agora. Não é nascimento desta semana (19/11/2026: LAMBADA x OLIMPO RECEP 465
        # nasceu 02/11 e foi lançada no dia 19; o haras publica só as parições da
        # semana) — vai para lista própria, com a data real. Soma no Δ, porque entra
        # no headcount agora.
        ini_janela = date.fromisoformat(rep.semana_inicio)
        atrasados = [k for k in fora_da_janela
                     if _NASC_ROSTER.get(k) and _NASC_ROSTER[k] < ini_janela]
        if atrasados:
            print(f"  [nascimentos] {len(atrasados)} parição(ões) de semana anterior "
                  f"lançada(s) só agora no roster — fora de 'Nascimentos na semana':")
            for k in atrasados:
                print(f"    - {k} (nasceu {_NASC_ROSTER[k]:%d/%m/%Y})")
            rep.detalhe["nascimentos_atrasados"] = [{
                "produto": k,
                "mae": (por_nome.get(k) or {}).get("mae"),
                "pai": (por_nome.get(k) or {}).get("pai"),
                "receptora": reg[k]["receptora"],
                "socio": _socio_da_recep(reg[k]["receptora"]),
                "data": _NASC_ROSTER[k].isoformat(),
                "local": (por_nome.get(k) or {}).get("local"),
            } for k in atrasados]
        sem_data = [k for k in fora_da_janela if k not in atrasados]
        if sem_data:
            print(f"  [nascimentos] {len(sem_data)} parição(ões) sem data na coluna "
                  f"NASCIMENTO do roster — contadas assim mesmo (a linha existe, a "
                  f"data não); pedir a data ao haras:")
            lista = rep.detalhe.setdefault("nascimentos_semana", [])
            for k in sem_data:
                linha = por_nome.get(k) or {}
                print(f"    - {k}")
                lista.append({
                    "produto": k,
                    "mae": linha.get("mae"), "pai": linha.get("pai"),
                    "receptora": reg[k]["receptora"],
                    "socio": _socio_da_recep(reg[k]["receptora"]),
                    "data": None, "local": linha.get("local"),
                    "origem": "roster (sem data)",
                })
            rep.producao["nascimentos"] = len(lista)

        # Nascimento NÃO é entrada — entrada e saída no Δ do headcount são
        # FÍSICAS: animal que chega de fora ou que sai da fazenda de verdade.
        # Potro nascido aqui não "entra" de lugar nenhum, já está na conta.
        # Errado antes: somava a `entradas_no_headcount`, dando '+02' quando o
        # relatório de 28/08/2026 diz '+00' — confirmado direto: 2 saídas físicas
        # na semana (GIM MATIZA + PODIO), nenhuma entrada. Fica só registrado
        # aqui pra quem precisar da abertura de nascimento-só-por-roster.
        rep.saidas["entradas_nascimento"] = len(desta)
    if da_safra:
        print(f"  [nascimentos] {len(da_safra)} parição(ões) da safra conhecidas só "
              f"pelo roster, somadas ao acumulado (a aba ESTAÇÃO não as tem):")
        for k in sorted(da_safra):
            marca = "  <- nesta semana" if k in desta else ""
            print(f"    - {k} (recep {reg[k]['receptora']}){marca}")


def _registra_caminhos(rep: Report):
    """rep.fontes tem o NOME do arquivo; aqui vai o caminho, para a auditoria dizer
    em qual pasta clicar. Um dict à parte para não mexer no formato de rep.fontes,
    que os snapshots antigos já gravaram."""
    rep.fontes_caminhos = {r: caminho_curto(f) for r, f in _FONTES_USADAS.items()}
    _avisa_troca_de_fonte(rep)
    rep.fontes_fora_de_lugar = sorted(FONTES_FORA_DE_LUGAR)


def _manual_vigente(semana: str, campo: str):
    """(valor, semana em que foi salvo) do campo manual que vale em `semana`.

    Vale o último salvo até ela. Até 30/09/2026 era por semana, sem herdar: a
    edição do dashboard ficava no localStorage de um navegador, a semana seguinte
    abria vazia e o pipeline nunca via o número. O Arthur decidiu que o dado se
    mantém e só muda quando alguém salva outro. Fonte: tabela semanal_manual do
    Supabase, gravada pelo dashboard do hub.

    Sem banco, o JSON local vale só para a própria semana, como antes: herdar dele
    ressuscitaria o 10 de 21/08/2026, que ninguém confirmou nas semanas seguintes
    (todas publicadas vazias)."""
    import os
    import requests
    from dotenv import dotenv_values
    cfg = dotenv_values(BASE_DIR / ".env")
    url = (cfg.get("SUPABASE_URL") or os.getenv("SUPABASE_URL") or "").rstrip("/")
    key = cfg.get("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if url and key:
        try:
            r = requests.get(f"{url}/rest/v1/semanal_manual",
                             params={"select": "semana,valor", "campo": f"eq.{campo}",
                                     "semana": f"lte.{semana}", "order": "semana"},
                             headers={"apikey": key, "Authorization": f"Bearer {key}"}, timeout=20)
            r.raise_for_status()
            linhas = r.json()
            return (linhas[-1]["valor"], linhas[-1]["semana"]) if linhas else (None, None)
        except Exception as exc:
            motivo = getattr(getattr(exc, "response", None), "status_code", None) or type(exc).__name__
            print(f"  [manual] semanal_manual do Supabase não respondeu ({motivo}) — "
                  f"usando só a semana no {MANUAL.name}")
    v = _manual(semana).get(campo)
    return v, (semana if v is not None else None)


def _aplica_manual(rep: Report):
    """Traz os campos manuais da semana para o relatório (ver _manual_vigente)."""
    ciclando, desde = _manual_vigente(rep.semana_atual, "doadoras_ciclando")
    rep.receptoras["doadoras_ciclando"] = ciclando
    if ciclando is None:
        print(f"  [manual] doadoras ciclando vazia em {rep.semana_atual} — preencher no "
              f"dashboard do hub (Editar); vale daquela semana em diante")
    elif desde != rep.semana_atual:
        print(f"  [manual] doadoras ciclando = {ciclando}, salvo em {desde}")

    # Nascimento que nenhuma planilha tem ainda (Arthur, 11/12/2026): LOUCURA DA PAO
    # GRANDE x FIGO DO YURI na receptora 536 — a ESTAÇÃO deu o 15D como '-' e o potro
    # nasceu fora do plantel. Mora em semanal_manual.json ('nascimentos'), só na semana
    # em que foi escrito, como o confirmado_placeholder. Entra em 'Nascimentos na
    # semana' com a OBS; fica FORA do headcount e do Δ, porque o potro não está no
    # plantel — entra lá quando o haras lançar. Se o roster já trouxer a mesma
    # receptora na semana, vale o roster.
    manuais = _manual(rep.semana_atual).get("nascimentos") or []
    if manuais:
        lista = rep.detalhe.setdefault("nascimentos_semana", [])
        ja = {_norm(n.get("receptora")) for n in lista}
        novos = [dict(n) for n in manuais if _norm(n.get("receptora")) not in ja]
        lista.extend(novos)
        rep.producao["nascimentos"] = len(lista)
        rep.producao["nascimentos_manual"] = len(novos)
        for n in novos:
            print(f"  [manual] nascimento incluído à mão: {n.get('produto')} "
                  f"(recep {n.get('receptora')})")

    # Entrada que a SAIDAS-ENTRADAS não tem (Arthur, 18/12/2026): EMBRIAO A COLETAR -
    # FETICHE CAR x MAJESTOSO ELFAR, comprado em leilão (MOVIMENTAÇÕES de 03/11/2026) e
    # só agora lançado no plantel. 'entradas' em semanal_manual.json, só na semana em
    # que foi escrito: entra em 'Entradas na semana' com a OBS e no '+' do Δ; fica fora
    # do headcount (embrião não é animal contado).
    ent_man = _manual(rep.semana_atual).get("entradas") or []
    if ent_man:
        lista = rep.detalhe.get("entradas_diff") or []
        ja = {_norm(e.get("animal")) for e in lista}
        novos = [dict(e, afeta_headcount=False) for e in ent_man
                 if _norm(e.get("animal")) not in ja]
        lista.extend(novos)
        rep.detalhe["entradas_diff"] = lista
        rep.saidas["entradas_semana"] = (rep.saidas.get("entradas_semana") or 0) + len(novos)
        rep.saidas["entradas_manual"] = len(novos)
        for e in novos:
            print(f"  [manual] entrada incluída à mão: {e.get('animal')}")


def _conferir_delta(rep: Report):
    """Δ do headcount = entradas - saídas. As duas contas vêm de fontes diferentes
    (CONTAGEM vs diff da população), então uma confere a outra. Divergir significa
    movimentação que não passou pelas planilhas — tem de aparecer, não sumir."""
    ent, sai = rep.saidas.get("entradas_semana"), rep.saidas.get("saidas_semana")
    if ent is not None and "entradas_no_headcount" not in rep.saidas:
        ent -= rep.saidas.get("entradas_manual") or 0     # entrada manual fica fora do Δ
    ent = rep.saidas.get("entradas_no_headcount", ent)
    sai = rep.saidas.get("saidas_no_headcount", sai)

    # O badge '+02 / -01' do dashboard tem de dizer a MESMA coisa que o relatorio, e
    # o relatorio abre o movimento de ANIMAIS: potro que nasceu entrou, animal
    # vendido saiu. Receptora nao entra nessa abertura — ela e contada a parte, e
    # receptora que vai pro socio sai da contagem sem aparecer ali.
    # A conta vem do roster, que e a lista de animais: quem entrou e quem saiu dele.
    # Usar o movimento que afeta o headcount dava '+2 / -3' em 21/08/2026, somando as
    # duas receptoras, contra o '+02 / -01' do relatorio.
    hist = _load_hist()
    prev_roster = None
    for wid in sorted(hist):
        if wid < rep.semana_atual and hist[wid].get("roster"):
            prev_roster = _roster_congelado(rep.semana_atual)
    # Fonte do roster mudou de uma semana para a outra? O diff não vale: o mensal
    # batiza o potro e o semanal o descrevia pelo cruzamento, então TODO potro
    # apareceria como uma saída mais uma entrada. Pular é o certo — inventar
    # movimentação é pior que não ter diff nesta semana.
    prev_fonte = None
    for wid in sorted(hist):
        if wid < rep.semana_atual and hist[wid].get("roster"):
            prev_fonte = hist[wid].get("roster_fonte")
    if prev_roster and prev_fonte != ROSTER_FONTE:
        print(f"  [roster] fonte mudou de {prev_fonte or 'controle_semanal'} para "
              f"{ROSTER_FONTE} — diff de roster PULADO nesta semana (nome de potro é "
              f"diferente nas duas planilhas). A partir da próxima o diff volta.")
        prev_roster = None
    if prev_roster and rep.roster:
        entraram = set(rep.roster) - set(prev_roster)
        sairam = set(prev_roster) - set(rep.roster)

        # O diff CRU do roster nao serve: renome aparece como uma saida mais uma
        # entrada. Em 21/08/2026 'PERSIA ING DA PAO GRANDE' virou 'PERSIA DA PAO
        # GRANDE' e o badge saiu '+3 / -2' no lugar de '+02 / -01'. Contamos por
        # CAUSA CONHECIDA — nascimento entra, saida lancada sai — e o que sobra do
        # diff vira aviso, em vez de virar numero.
        # parição de semana passada lançada agora também entra no headcount agora
        # nascimento manual fica fora do Δ: o potro não está no plantel (ver _aplica_manual)
        nasc = ((rep.producao.get("nascimentos") or 0)
                + len(rep.detalhe.get("nascimentos_atrasados") or [])
                - (rep.producao.get("nascimentos_manual") or 0)
                - (rep.producao.get("nascimentos_obito") or 0))
        lancadas ={_norm(e.get("animal")) for e in (rep.detalhe.get("saidas_diff") or [])
                    + (rep.detalhe.get("saidas_plantel") or [])}
        saiu_com_lancamento = {n for n in sairam if _norm(n) in lancadas}
        if rep.saidas.get("fonte") == "SAIDAS-ENTRADAS":
            # A aba oficial é a fonte da abertura quando existe: o diff do roster é
            # só do PLANTEL, então perde receptora (a 397 foi pro sócio e saiu da
            # conta) e conta como entrada apenas nascimento (o NASDAQ, ENTRADA-SOCIO,
            # ficava de fora). Deu +0/-5 numa semana de +1/-6.
            # NASCIMENTO ENTRA NO Δ. O '+' do relatório é a abertura de ANIMAIS, e o
            # potro é animal novo na conta: 17/07 (+01, 1 nascimento), 24/07 (+01, 1),
            # 21/08 (+02, 2) e 18/09/2026 (+02, 2) — quatro semanas, mesma regra.
            # Havia aqui o oposto, tirado de 28/08/2026, onde o relatório publicou
            # '+00' — mas naquela semana ele também publicou nascimentos '--', isto é,
            # não reconheceu as duas parições que só o roster tinha. A exceção era o
            # relatório omitindo o nascimento, não o nascimento ficando fora do Δ.
            # Isso NÃO faz do nascimento uma entrada física: ele continua fora de
            # `entradas_semana` (o animal não chegou de lugar nenhum), só aparece na
            # abertura do Δ, que é o que o haras publica.
            rep.headcount["delta_entradas"] = (rep.saidas.get("entradas_no_headcount") or 0) + nasc
            rep.headcount["delta_saidas"] = rep.saidas.get("saidas_no_headcount") or 0
        else:
            rep.headcount["delta_entradas"] = nasc
            rep.headcount["delta_saidas"] = len(saiu_com_lancamento)

        # Quem entrou no roster por ter nascido: produto pelo nome, ou nome batizado
        # que está na lista de nascimentos da semana. É o que explica a variação do
        # total sem ser entrada física (ver o aviso do Δ, no fim desta função).
        nomes_nasc = {_norm(n.get("produto"))
                      for n in (rep.detalhe.get("nascimentos_semana") or [])}
        rep.headcount["delta_nascimentos"] = len(
            [n for n in entraram if RE_PRODUTO.search(_norm(n)) or _norm(n) in nomes_nasc])

        sem_causa_saida = sorted(sairam - saiu_com_lancamento)
        sem_causa_entrada = sorted(
            n for n in entraram if not RE_PRODUTO.search(_norm(n)))
        if sem_causa_saida or sem_causa_entrada:
            print(f"  [roster] movimento sem causa lançada — provavel renome, "
                  f"conferir: saiu {sem_causa_saida or '—'}; entrou "
                  f"{sem_causa_entrada or '—'}")
        rep.detalhe["animais_entraram"] = sorted(entraram)
        rep.detalhe["animais_sairam"] = sorted(sairam)
    else:
        rep.headcount["delta_entradas"] = ent
        rep.headcount["delta_saidas"] = sai
    # Entrada manual (embrião a coletar, ver _aplica_manual) NÃO entra no Δ: o Δ
    # abre o headcount (animais + receptoras) e embrião só conta quando nasce. Em
    # 18/12/2026 ela foi para o '+' e o haras viu 181 → 181 com '+1 / −0'.
    delta = rep.headcount.get("delta")
    if None in (ent, sai) or delta is None:
        return
    # Nascimento move o TOTAL sem ser entrada. O potro já era do plantel como embrião
    # confirmado (regra do Arthur, 18/09/2026): ele não chega de fora, só deixa de ser
    # embrião e passa a contar como animal. Por isso ele não entra em `entradas` — mas
    # a variação do total tem de ser lida com ele dentro, senão toda semana com
    # parição acusa movimentação fantasma. Em 17/09/2026 o aviso saiu com +2 de
    # headcount contra +0/-0 de movimento, e as duas contas estavam certas: os dois
    # potros das recep 453 e 440.
    nascidos = (rep.headcount.get("delta_nascimentos")
                or rep.saidas.get("entradas_nascimento") or 0)
    # Receptora que entra ou sai da contagem (vai pro sócio, chega do arrendamento de
    # fora) mexe no TOTAL e não aparece na abertura de animais — regra antiga, ver
    # CLASSIF_FORA_DO_DELTA. Sem descontar, a 532 indo pro sócio em 02/10/2026 dava
    # alarme de "movimentação não registrada" numa semana que fechava certinho.
    ant_snap = None
    for wid, snap in sorted(_load_hist().items()):
        if _is_iso(wid) and wid < rep.semana_atual:
            ant_snap = snap
    rec_ant = (((ant_snap or {}).get("headcount_detalhe") or {})
               .get("TOTAL GERAL") or {}).get("receptoras")
    rec_cur = ((rep.headcount.get("detalhe") or {}).get("TOTAL GERAL") or {}).get("receptoras")
    var_rec = (rec_cur - rec_ant) if None not in (rec_ant, rec_cur) else 0
    # Receptora que JÁ está na abertura (afeta_headcount) não entra de novo pela
    # variação: as 3 compradas em 26/11/2026 davam '+3/-3 +3 receptora(s)'.
    def _recep_na_abertura(lst):
        return sum(1 for x in lst or [] if x.get("afeta_headcount")
                   and _norm(x.get("animal")).startswith("RECEPTORA"))
    var_rec -= (_recep_na_abertura(rep.detalhe.get("entradas_diff"))
                - _recep_na_abertura((rep.detalhe.get("saidas_diff") or [])
                                     + (rep.detalhe.get("saidas_plantel") or [])))
    if ent + nascidos - sai + var_rec != delta:
        extra = f" + {nascidos} nascimento(s)" if nascidos else ""
        extra += f" {var_rec:+d} receptora(s)" if var_rec else ""
        print(f"  [Δ] headcount variou {delta:+d} mas o diff da população dá "
              f"+{ent}/-{sai}{extra} (líquido {ent + nascidos - sai + var_rec:+d}) — "
              f"conferir: uma das duas fontes não registrou alguma movimentação")


def _chave_estavel(k: str) -> str:
    """A chave do confirmado (doadora|garanhão|receptora|data_ia) SEM a receptora.

    A receptora é o campo que o haras preenche depois: em 17/09/2026 o JAVA DA PAO
    GRANDE x XODÓ PORTEIRA AZUL, confirmado em 03/09 e já contado naquela semana,
    passou de '...|None|2026-08-10' para '...|7|2026-08-10' só porque digitaram o
    número da receptora — e reapareceu como confirmação nova duas semanas depois da
    real, levando 'Confirmados semana' a 1 numa semana sem confirmação nenhuma.
    Mesma doença do nome do cotista em PARICOES_EXTRA: identidade que muda quando a
    planilha é completada não serve de chave.

    Comparar sem a receptora NÃO perde o embrião gêmeo (mesma doadora × garanhão ×
    IA em duas receptoras): a comparação é por CONTAGEM, não por presença — ver
    _novos_confirmados."""
    partes = k.split("|")
    return "|".join(partes[:2] + partes[3:]) if len(partes) == 4 else k


def _partes_chave(k: str):
    p = (k.split("|") + [None] * 4)[:4]
    return [None if x in (None, "", "None") else x for x in p]


def _novos_confirmados(cur: dict, prev_keys) -> list:
    """Confirmados de hoje que o snapshot anterior não tinha.

    Identidade = doadora × garanhão, e mais UM dos dois campos que o haras costuma
    completar ou corrigir depois: a receptora (quando as duas semanas a têm) OU a
    data da IA. Basta um bater. Por chave inteira, cada correção virava confirmação
    nova: em 17/09/2026 a receptora do JAVA DA PAO GRANDE x XODÓ PORTEIRA AZUL foi
    preenchida ('None' -> '7'); em 02/10/2026 a IA dele foi de 10/08 para 12/08 — e
    nas duas vezes o mesmo embrião, confirmado em agosto, voltou a ser publicado
    como confirmado da semana.

    Cada linha antiga só serve de par para uma linha nova, então embrião gêmeo
    (mesma doadora × garanhão × IA em duas receptoras) continua contando."""
    def _mesmo(r, ia, r0, ia0):
        # receptora conhecida dos dois lados é a identidade forte: igual = mesmo
        # embrião (IA corrigida não importa), diferente = outro embrião (gêmeo)
        if r and r0:
            return _chave_recep(r) == _chave_recep(r0)
        # receptora faltando de um lado: vale a IA, aceitando correção de digitação.
        # O JAVA x XODÓ do mês de setembro tinha receptora 'None' e IA 10/08 no
        # snapshot de 28/08; em 02/10 tinha receptora 7 e IA 12/08 — nada batia e ele
        # entrava de novo no acumulado do mês.
        if ia and ia0:
            try:
                return abs((date.fromisoformat(ia) - date.fromisoformat(ia0)).days) <= 15
            except ValueError:
                return ia == ia0
        return False

    antes = [_partes_chave(k) for k in prev_keys]
    usados = set()
    novos = []
    for k, e in cur.items():
        d, g, r, ia = _partes_chave(k)
        par = None
        for i, (d0, g0, r0, ia0) in enumerate(antes):
            if i in usados or d0 != d or g0 != g:
                continue
            if _mesmo(r, ia, r0, ia0):
                par = i
                break
        if par is None:
            novos.append(e)
        else:
            usados.add(par)
    return novos


CONFIRMADOS_EXTRA = BASE_DIR / "_cache" / "confirmados_extra.json"


def _chave_recep(nome) -> str:
    """Número da receptora como as duas planilhas o escrevem.

    A de receptoras batiza ('511 (ERA 207 SABE)', '07 ALAZA', '526 (CASTANHA
    ANDRADE)') e a ESTAÇÃO guarda só o número ('511', '7', '526'). Sem isto a mesma
    prenhez entra como duas — uma pela receptora, outra pela estação — e o acumulado
    conta em dobro assim que o haras lança o diagnóstico."""
    token = _norm(nome).split()[0] if _norm(nome) else ""
    return token.lstrip("0") or token


def _registro_confirmados_extra() -> dict:
    """{receptora: {semana, safra}} das prenhezes contadas pela planilha de
    receptoras. Só leitura — quem grava é _confirmados_por_receptora."""
    if not CONFIRMADOS_EXTRA.exists():
        return {}
    try:
        return json.loads(CONFIRMADOS_EXTRA.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _confirmados_por_receptora(rep: Report) -> list:
    """Confirmação que a PLANILHA DE RECEPTORAS mostra e a ESTAÇÃO ainda não tem.

    Mesmo padrão do fallback de saídas: o haras faz o diagnóstico, marca a receptora
    como PRENHA e só depois lança a série 15D/30D/45D/60D na estação de monta. Em
    18/09/2026 o quadro da sala listava 6 confirmados, as linhas existiam na ESTAÇÃO
    (recep 7, 526, 77, 362, 511, 517) e só a recep 7 tinha diagnóstico — as outras 5
    apareciam apenas como PRENHA na planilha de receptoras, e o card publicava 0.

    Receptora que passa a PRENHA no diff da semana conta como confirmação, marcada
    com a origem para a falta do lançamento continuar visível."""
    reg = {}
    if CONFIRMADOS_EXTRA.exists():
        try:
            reg = json.loads(CONFIRMADOS_EXTRA.read_text(encoding="utf-8"))
        except Exception:
            reg = {}

    # O que foi registrado NESTA semana é recalculado a cada rodada: refazer o
    # fechamento depois de o haras corrigir a planilha (ou depois de o fallback das
    # receptoras segurar uma regressão) não pode manter prenhez que deixou de existir.
    # Foi o caso de 440 e 453 em 02/10/2026.
    reg = {k: v for k, v in reg.items() if v.get("semana") != rep.semana_atual}
    ant = _arquivo_anterior(rep.semana_atual).get("receptoras") or []
    if ant:
        antes = {_norm(l.get("animal")): _norm(l.get("status")) for l in ant}
        for animal, info in sorted(_receptoras_info().items()):
            st_antes = antes.get(animal)
            if st_antes is None or _chave_recep(animal) in reg:
                continue
            if (animal, "status") in _RECEP_REVERSOES:
                continue          # voltou a PRENHA na troca de arquivo: não é prenhez nova
            if _norm(info.get("status")).startswith("PRENHA") and not st_antes.startswith("PRENHA"):
                reg[_chave_recep(animal)] = {"semana": rep.semana_atual,
                                             "safra": SAFRA_ATUAL}
        _grava_estado(CONFIRMADOS_EXTRA, reg)

    # O registro é CUMULATIVO em disco, pelo mesmo motivo de PARICOES_EXTRA: a prenhez
    # só é "nova" na semana em que aparece, e o acumulado da safra não pode cair na
    # semana seguinte por ela ter deixado de ser novidade.
    na_estacao = {_chave_recep(e.get("receptora")) for e in rep.confirmed}
    out, sem_linha = [], []
    for k, v in sorted(reg.items()):
        if v.get("safra") != SAFRA_ATUAL or k in na_estacao:
            continue
        linha = _EMBRIAO_POR_RECEP.get(k)
        if not linha:
            # Sem linha na ESTAÇÃO não há embrião desta safra para confirmar — NÃO
            # conta, só avisa. Contava, e saía no painel como linha vazia com o número
            # da receptora: em 02/10/2026 as recep 440 e 453 passaram de 'VAZIA POTRO
            # AO PÉ' para 'PRENHA' ainda com o embrião ANTIGO na planilha (os potros
            # que nasceram em 18/09) e viraram dois confirmados fantasmas, além de
            # subir o acumulado da estação. O haras confirmou só o LIBRA x LATINO.
            sem_linha.append(k)
            continue
        # MESMOS campos das outras confirmações — doadora × garanhão × receptora é o
        # que o haras publica e o que a tabela do dashboard já sabe renderizar. A
        # marca de origem fica no log e no registro em disco, não vira coluna nova.
        out.append(dict(linha, confirmado=True, semana=v["semana"]))
    desta = [c for c in out if c["semana"] == rep.semana_atual]
    if desta:
        print(f"  [confirmados] {len(desta)} confirmação(ões) vistas só pela planilha "
              f"de receptoras — a estação de monta não tem o 60D lançado:")
        for n in desta:
            print(f"    - {n.get('doadora') or '?'} x {n.get('garanhao') or '?'} "
                  f"(recep {n.get('receptora')})")
    if sem_linha:
        info = _receptoras_info()
        def _emb(k):
            for nome, i in info.items():
                if _chave_recep(nome) == k:
                    return i.get("embriao") or "sem embrião na planilha"
            return "?"
        print(f"  [confirmados] {len(sem_linha)} receptora(s) PRENHA sem embrião da safra "
              f"na aba ESTAÇÃO — fora da conta, conferir com o haras: "
              + "; ".join(f"{k} ({_emb(k)})" for k in sem_linha))
    ja_na_estacao = [k for k in reg if k in na_estacao and reg[k].get("safra") == SAFRA_ATUAL]
    if ja_na_estacao:
        print(f"  [confirmados] {len(ja_na_estacao)} já lançada(s) na estação de monta, "
              f"contadas por lá: " + ", ".join(sorted(ja_na_estacao)))
    return sorted(out, key=lambda v: (v["semana"], str(v.get("receptora"))))


# Colunas que saem da TABELA de confirmados (só dela — em pendentes, por exemplo,
# `categoria` distingue potro de doadora e fica). A seção já diz que é embrião, da
# safra corrente e da semana do fechamento: repetir isso em três colunas empurrava
# doadora e garanhão, que é o que o haras publica, para o fim da linha.
CONFIRMADO_COLS_FORA = ("categoria", "safra", "semana")


def _confirmado_publicavel(e: dict) -> dict:
    return {k: v for k, v in e.items() if k not in CONFIRMADO_COLS_FORA}


def _compute_confirmados_diff(rep: Report):
    """Confirmados na semana = embriões que viraram +/-=OK vs o snapshot anterior
    (novos no conjunto de confirmados). Forward: precisa de 2 semanas capturadas."""
    hist = _load_hist()
    prev_keys = None
    for wid in sorted(hist):
        if wid < rep.semana_atual and hist[wid].get("confirmed_keys") is not None:
            prev_keys = hist[wid]["confirmed_keys"]
    cur = {e["key"]: e for e in rep.confirmed}
    if prev_keys is not None:
        candidatos = _novos_confirmados(cur, prev_keys)
        # Já contado numa semana anterior pela planilha de receptoras não é novo:
        # quando o haras lança o 15D na ESTAÇÃO, o embrião sai do registro de
        # confirmados_extra e passa a constar aqui — e, comparado com o snapshot da
        # semana passada (que não o tinha pela ESTAÇÃO), pareceria confirmação desta
        # semana. Em 02/10/2026 seriam as 5 receptoras de 18/09 contadas de novo.
        ja_contados = {k for k, v in _registro_confirmados_extra().items()
                       if v.get("semana", "") < rep.semana_atual}
        recontados = [e for e in candidatos if _chave_recep(e.get("receptora")) in ja_contados]
        if recontados:
            print(f"  [confirmados] {len(recontados)} com 15D lançado agora, já contada(s) "
                  f"em semana anterior pela planilha de receptoras — fora desta semana: "
                  + ", ".join(str(e.get("receptora")) for e in recontados))
            candidatos = [e for e in candidatos if e not in recontados]
        # Uma cobrição confirmada não pode ter IA no futuro — confirmação é IA+60d.
        # Achado em 28/08/2026: FACEIRA MAPEJO x IMPERIO SAPECADO só existe na cópia
        # do master na pasta da safra NOVA (a antiga nunca teve a linha), com IA
        # 26/09/2026 e parição JÁ LANÇADA em 15/08/2026 — nasceu antes de cobrir.
        # É erro de digitação na planilha do haras (ano da cobrição), não confirmação
        # nova; contar isso como "confirmado esta semana" é publicar lixo de dado.
        hoje = date.today()
        novos, suspeitos = [], []
        for e in candidatos:
            ia = date.fromisoformat(e["data_ia"]) if e.get("data_ia") else None
            if ia and ia > hoje:
                suspeitos.append(e)
            else:
                novos.append(e)
        if suspeitos:
            print(f"  [confirmados] {len(suspeitos)} confirmação(ões) com IA no futuro, "
                  f"fora da contagem (provável erro de digitação na fonte): " +
                  "; ".join(f"{e['doadora']} x {e['garanhao']} (IA {e['data_ia']})"
                            for e in suspeitos))
        # Confirmação que só a planilha de receptoras tem entra aqui, sem duplicar o
        # que a ESTAÇÃO já entregou (casa pela receptora).
        por_recep = _confirmados_por_receptora(rep)
        desta_semana = [c for c in por_recep if c["semana"] == rep.semana_atual]
        rep.producao["confirmados_semana"] = len(novos) + len(desta_semana)
        rep.detalhe["confirmados_semana"] = [_confirmado_publicavel(e)
                                             for e in novos + desta_semana]
        # ACUMULADO DA ESTAÇÃO conta confirmado, venha de onde vier (regra do Arthur,
        # 18/09/2026: "5 na semana, 5 no mês e 6 confirmados na estação"). O 6º é a
        # recep 7, que já está na aba ESTAÇÃO; as outras 5 só existem como PRENHA na
        # planilha de receptoras e somam aqui até o 60D ser lançado — quando for, elas
        # saem deste bloco e entram pela estação, sem trocar o total.
        rep.detalhe["confirmados_por_receptora"] = por_recep
        if por_recep:
            rep.producao["acumulado_estacao"] = (
                rep.producao.get("acumulado_estacao") or 0) + len(por_recep)
            rep.producao["acumulado_estacao_por_receptora"] = len(por_recep)
    else:
        # BOOTSTRAP: 1ª captura → semeia do relatório oficial
        dx = (rep.docx_ref or {}).get(rep.semana_atual, {}).get("producao", {})
        rep.producao["confirmados_semana"] = dx.get("confirmados_semana")
        rep.detalhe["confirmados_semana"] = []

    # ACUMULADO NO MÊS = novos confirmados desde o último snapshot ANTES do mês de
    # referência (docx "--" = 0; acumulado parado no mês → 0). Não usa IA+60 (proxy ruim).
    #
    # Mês de referência = mês em que a JANELA COMEÇA, não o do fechamento. Regra do
    # Arthur em 04/09/2026: "como essa semana ainda pegou parte de agosto, estamos
    # considerando o final mês de agosto" — e a liberação daquela semana escreve
    # "Acumulado no mês (agosto): 01". Com o mês do fechamento (setembro) dava 0
    # contra 1 divulgado, na semana que atravessa a virada do mês.
    #
    # AJUSTE de 06/11/2026: é o mês do PRIMEIRO DIA ÚTIL da janela, não do primeiro dia.
    # A janela 31/10–06/11/2026 abre num sábado e todos os dias úteis são de novembro
    # ("a semana toda foi novembro" — Arthur); pela data de abertura o card dizia
    # outubro. A de 04/09 continua agosto: a janela 29/08–04/09 tem a segunda 31/08.
    #
    # AJUSTE de 04/12/2026: é o mês do FECHAMENTO (sexta). A janela 30/11–04/12 abre
    # numa segunda de novembro e o card dizia novembro; o Arthur: "dezembro". As
    # semanas de 04/09 e 06/11 estão congeladas e não mudam.
    d_ref = date.fromisoformat(rep.semana_fim)
    while d_ref.weekday() >= 5:                        # sábado/domingo não fecham o mês
        d_ref -= timedelta(days=1)
    mes_ref = d_ref.isoformat()[:7]                    # YYYY-MM do fechamento da janela
    rep.producao["mes_referencia"] = mes_ref
    rep.producao["mes_referencia_rotulo"] = MESES_PT[int(mes_ref[5:7]) - 1]
    month_start = mes_ref + "-01"                      # YYYY-MM-01
    prev_month_keys = None
    for wid in sorted(hist):
        if wid < month_start and hist[wid].get("confirmed_keys") is not None:
            prev_month_keys = hist[wid]["confirmed_keys"]
    if prev_month_keys is not None:
        # Mesmo filtro de IA-no-futuro do "Confirmados semana" logo acima — esquecido
        # aqui até 28/08/2026: a FACEIRA MAPEJO (IA 26/09/2026, erro de digitação)
        # ficava fora de "Confirmados semana" mas ainda inflava "Acumulado no mês"
        # em +1, porque este bloco fazia o próprio diff sem reaproveitar `novos`.
        # Mesma chave estável do diff semanal: receptora preenchida depois não é
        # confirmação nova aqui também.
        hoje = date.today()
        def _ia_no_futuro(e):
            ia_iso = e.get("data_ia")
            return bool(ia_iso and date.fromisoformat(ia_iso) > hoje)
        # As confirmações vistas pela planilha de receptoras entram no mês pela SEMANA
        # em que foram registradas — elas não têm chave na ESTAÇÃO para o diff pegar.
        do_mes = [c for c in (rep.detalhe.get("confirmados_por_receptora") or [])
                  if c.get("semana", "") >= month_start]
        # Mesma trava contra recontagem do diff semanal, na escala do mês: embrião
        # contado pela planilha de receptoras num mês ANTERIOR e com o 15D lançado só
        # agora aparece no diff contra o snapshot de antes do mês — e entraria de novo.
        do_mes_anterior = {k for k, v in _registro_confirmados_extra().items()
                           if v.get("semana", "") < month_start}
        # Confirmação nova DEPOIS do fim do mês de referência é do mês seguinte. Na
        # semana 31/10–06/11/2026 o mês é outubro (janela abre em 31/10), e a única
        # confirmação (LIBRA x FAVORITO, 15D em 01/11) entrava em outubro: 6 contra
        # "Acumulado no mês (outubro): 05" do haras. Ela entra em novembro na semana
        # seguinte, cujo diff é contra o último snapshot de outubro.
        fim_mes = (date.fromisoformat(month_start) + timedelta(days=32)).replace(day=1)
        def _depois_do_mes(e):
            dc = e.get("data_confirmacao")
            return bool(dc and date.fromisoformat(dc) >= fim_mes)
        rep.producao["acumulado_mes"] = sum(
            1 for e in _novos_confirmados(cur, prev_month_keys)
            if not _ia_no_futuro(e) and not _depois_do_mes(e)
            and _chave_recep(e.get("receptora")) not in do_mes_anterior) + len(do_mes)
    else:
        dxp = (rep.docx_ref or {}).get(rep.semana_atual, {}).get("producao", {})
        rep.producao["acumulado_mes"] = dxp.get("acumulado_mes") or 0   # "--" = 0

    # PLACEHOLDER manual: confirmação que o haras já anunciou mas ainda não lançou
    # na ESTAÇÃO (falta detalhe, o Alexandre vai passar). Em 28/08/2026 é o 1º
    # confirmado da safra 26/27 — sem isto "Confirmados semana" e "Acumulado
    # estação (safra nova)" ficam 0 até o lançamento chegar, quando o relatório
    # oficial já publica 1. Só vale para a semana em que foi escrito — semana sem
    # entrada não herda nada, mesmo padrão do doadoras_ciclando.
    placeholder = _manual(rep.semana_atual).get("confirmado_placeholder")
    if placeholder:
        rep.producao["confirmados_semana"] = (rep.producao.get("confirmados_semana") or 0) + 1
        rep.producao["acumulado_estacao_proxima"] = (
            rep.producao.get("acumulado_estacao_proxima") or 0) + 1
        # "obs" fica só no manual (nota pra quem mexe no arquivo depois) — não vai
        # pro dashboard, que é visto pelo time. A linha ali é doadora/garanhão/safra,
        # igual às outras, sem comentário solto no meio do dado.
        rep.detalhe.setdefault("confirmados_semana", []).append({
            "doadora": placeholder.get("doadora"),
            "garanhao": placeholder.get("garanhao"),
            "safra": placeholder.get("safra"),
            "placeholder": True,
        })
        print(f"  [manual] placeholder de confirmação aplicado: "
              f"{placeholder.get('doadora')} x {placeholder.get('garanhao')} "
              f"— {placeholder.get('obs', 'aguardando lançamento na ESTAÇÃO')}")


# Semanas que fecharam na SEGUNDA seguinte à sexta, por decisão do Arthur: sexta
# -> último dia da semana. Natal e Confraternização de 2026 caíram na sexta; o
# fechamento do Natal rodou em 28/12 e saiu como semana nova (28/12–01/01). Com a
# entrada aqui ficam 21/12–28/12 e 29/12–04/01. A agenda continua antecipando para
# quinta (luxor-planejamento-functions); um run na segunda listada substitui o dela.
SEMANAS_ESTENDIDAS = {
    "2026-12-25": "2026-12-28",
    "2027-01-01": "2027-01-04",
}


def sexta_da_semana(d: date) -> date:
    """Sexta-feira da semana de `d` — a chave do snapshot.

    A chave era a DATA DO RUN, e por isso rodar no meio da semana criava uma
    semana nova: o histórico tem 3 quintas entre 31 sextas, e a semana seguinte
    a uma delas fechou com janela de 8 dias. Com a âncora na sexta, rodar
    segunda, quarta e sexta grava na MESMA entrada e o último run manda — que é
    como o fechamento semanal funciona de fato. Rodou só até quinta e não teve
    sexta? A entrada continua sendo a da sexta, com `apurado_ate` dizendo até
    quando o dado vai.

    Sábado e domingo caem na sexta que acabou de passar (não na seguinte): a
    semana já fechou, um run no fim de semana é atraso, não adiantamento.

    Exceção: SEMANAS_ESTENDIDAS — sexta feriado em que o fechamento ficou para a
    segunda seguinte. Até essa segunda, o run ainda é da semana que acabou.
    """
    iso = d.isoformat()
    for sexta, ate in SEMANAS_ESTENDIDAS.items():
        if sexta < iso <= ate:
            return date.fromisoformat(sexta)
    return d + timedelta(days=4 - d.weekday())


def _snap_from_rep(rep: Report) -> dict:
    """Snapshot completo desta run (mesmo schema do _map_docx_to_snap)."""
    return {
        "source": "extractor",
        # Até onde o dado desta entrada vai de verdade. A chave é sempre a sexta;
        # este campo é o dia do fechamento. É ele que abre a janela da semana
        # seguinte — senão um fechamento na quinta faria sexta virar um vão.
        "apurado_ate": rep.semana_fim,
        "acumulado_estacao": rep.producao.get("acumulado_estacao"),
        # Mesmo esquecimento do fontes_caminhos: computado em rep.producao, nunca
        # copiado pro snapshot. É a acumulada da SAFRA NOVA — conceito diferente de
        # 'acumulado no mês' (esse é confirmação nova no mês corrente, qualquer
        # safra; aquele é confirmação nova desde que a safra nova começou).
        "acumulado_estacao_proxima": rep.producao.get("acumulado_estacao_proxima"),
        # Mesmo esquecimento, quarta vez: sem isto o card do dashboard nunca aparecia
        # — o skip é 'sem safra_proxima_rotulo, esconde', e o rótulo nunca chegava
        # no snapshot pra além de ser calculado em rep.producao.
        "safra_atual_rotulo": rep.producao.get("safra_atual_rotulo"),
        "safra_proxima_rotulo": rep.producao.get("safra_proxima_rotulo"),
        "confirmados_semana": rep.producao.get("confirmados_semana"),
        "acumulado_mes": rep.producao.get("acumulado_mes"),
        # o mês do acumulado é o da ABERTURA da janela (ver mes_ref): na semana que
        # atravessa a virada, o card tem de dizer qual mês está somando
        "mes_referencia_rotulo": rep.producao.get("mes_referencia_rotulo"),
        "nascimentos": rep.producao.get("nascimentos"),
        "abortos_obitos": rep.producao.get("abortos_obitos"),
        "acumulado_estacao_split": rep.producao.get("acumulado_estacao_split"),
        "receptoras": rep.receptoras,
        "headcount": {k: v for k, v in rep.headcount.items() if k != "detalhe"},
        # a abertura animais/receptoras por local ia fora do snapshot, então quem quisesse
        # a contagem de um mês passado só tinha a aba CONTAGEM — que é retrato AO VIVO e
        # fazia o slide de junho do comitê exibir a contagem de agosto.
        "headcount_detalhe": rep.headcount.get("detalhe"),
        "terceiros": {k: v for k, v in rep.terceiros.items() if k != "painel"},
        "movimento": {"saidas": rep.saidas.get("saidas_semana"),
                      "entradas": rep.saidas.get("entradas_semana"),
                      "transferencias": rep.saidas.get("transferencias_semana")},
        "detalhe": {
            "confirmados": rep.detalhe.get("confirmados_semana"),
            "nascimentos": rep.detalhe.get("nascimentos_semana"),
            "nascimentos_atrasados": rep.detalhe.get("nascimentos_atrasados"),
            "abortos_obitos": rep.detalhe.get("abortos_obitos_semana"),
            "saidas": rep.detalhe.get("saidas_diff"),
            # saíram do plantel sem sair fisicamente (já estavam no sócio): entram no
            # Δ do headcount e não em 'Saídas na semana' — ver _compute_movimento
            "saidas_plantel": rep.detalhe.get("saidas_plantel"),
            "entradas": rep.detalhe.get("entradas_diff"),
            # cancelamento que o cadastro do haras não acompanhou: fica de fora do
            # headcount e não aparecia em relatório nenhum (ver _cancelamentos_pendentes)
            "cancelamentos_pendentes": rep.detalhe.get("cancelamentos_pendentes"),
            "pendentes_saida": rep.detalhe.get("pendentes_saida"),
            "contratos_pendentes": rep.detalhe.get("contratos_pendentes"),
            # Faltava esta — mesmo esquecimento do fontes_caminhos e do
            # acumulado_estacao_proxima: existe em rep.detalhe, nunca chegava no
            # dict congelado. É a lista que a seção 4 (Terceiros na propriedade /
            # vendidos pendentes) mostra; sem isto ela renderiza vazia mesmo com o
            # KPI certo ao lado, porque o KPI lê rep.terceiros e a tabela lê o snapshot.
            "terceiros_propriedade": rep.detalhe.get("terceiros_propriedade"),
            "terceiros_vendidos": rep.detalhe.get("terceiros_vendidos"),
            "terceiros_vendidos_embrioes": rep.detalhe.get("terceiros_vendidos_embrioes"),
            "terceiros_sociedade": rep.detalhe.get("terceiros_sociedade"),
            "terceiros_sociedade_embrioes": rep.detalhe.get("terceiros_sociedade_embrioes"),
            "transferencias": rep.detalhe.get("transferencias_internas"),
        },
        "roster": rep.roster,
        "roster_fonte": ROSTER_FONTE,
        "receptoras_locais": rep.receptoras_locais,
        "populacao": rep.populacao,
        "confirmed_keys": [e["key"] for e in rep.confirmed],
        # Sem isto o snapshot esquece de onde cada número saiu — achado em
        # 28/08/2026 quando a auditoria publicou zero caminho de arquivo pra
        # semana inteira: rep.fontes_caminhos existia, _registra_caminhos rodava,
        # mas _snap_from_rep nunca copiava pro dict que de fato é congelado.
        "fontes_caminhos": rep.fontes_caminhos,
        "fontes_fora_de_lugar": rep.fontes_fora_de_lugar,
    }


def _persist_snapshot(rep: Report):
    """Congela o snapshot CALCULADO desta semana. O que vai pro dash é sempre calculado
    aqui — o docx nunca vira dado, só valida (ver rep.docx_ref)."""
    hist = _load_hist()
    hist[rep.semana_atual] = _snap_from_rep(rep)
    _grava_estado(HIST_SNAPSHOTS, hist)
    rep.snapshots = hist


def _load_docx_ref() -> dict:
    """Números dos relatórios oficiais (semanal_docx.json), keyed by data de referência.
    Usado SÓ como overlay de validação no dash — nunca como dado."""
    fp = BASES_DIR / "semanal_docx.json"
    if not fp.exists():
        return {}
    out = {}
    for w in json.loads(fp.read_text(encoding="utf-8")):
        out[w["ref"]] = w
    return out


class _SemAlvo(dict):
    """Sem liberação da semana, todo alvo é None e o _cmp não imprime comparação."""
    def __getitem__(self, k):
        return None
    def get(self, k, d=None):
        return None


def _cmp(label, got, target):
    flag = "" if target is None else ("  OK" if got == target else f"  (docx: {target})")
    print(f"    {label:38} {got}{flag}")


def print_report(rep: Report):
    alvo = _alvos(rep)
    DOCX_1707 = _SemAlvo() if not alvo else alvo
    print("=" * 66)
    print(f"ATUALIZAÇÃO SEMANAL — {rep.semana_inicio} a {rep.semana_fim}")
    print("=" * 66)
    print("Comparando com: " + ("liberação do haras de "
          + rep.semana_atual if alvo else "nada — o haras ainda não liberou esta semana"))
    print("Fontes:")
    for k, v in rep.fontes.items():
        print(f"    {k}: {v}")
    print("\n1) PRODUÇÃO")
    _cmp("Acumulado na estação", rep.producao["acumulado_estacao"], DOCX_1707["acumulado_estacao"])
    print(f"        split PG/sócio/vendido: {rep.producao['acumulado_estacao_split']}")
    _cmp("Embriões confirmados na semana", rep.producao["confirmados_semana"], DOCX_1707["confirmados_semana"])
    _cmp("Acumulado no mês", rep.producao["acumulado_mes"], None)
    _cmp("Nascimentos na semana", rep.producao["nascimentos"], DOCX_1707["nascimentos"])
    _cmp("Abortos / óbitos na semana", rep.producao["abortos_obitos"], DOCX_1707["abortos_obitos"])
    print("\n2) RECEPTORAS (rebanho ativo = FPG + ARRENDAMENTO)")
    _cmp("Total receptoras", rep.receptoras["total"], DOCX_1707["receptoras_total"])
    _cmp("Prenhas", rep.receptoras["prenhas"], DOCX_1707["receptoras_prenhas"])
    _cmp("Vazias", rep.receptoras["vazias"], DOCX_1707["receptoras_vazias"])
    _cmp("Índice eficiência (vazias/doadoras)", rep.receptoras["indice_eficiencia"], None)
    print("\n3) HEADCOUNT")
    _cmp("Total geral", rep.headcount["total"], DOCX_1707["headcount_total"])
    _cmp("Fazenda Pão Grande", rep.headcount["fazenda_pg"], DOCX_1707["headcount_fpg"])
    _cmp("Arrendamento", rep.headcount["arrendamento"], DOCX_1707["headcount_arr"])
    _cmp("Centro de Treinamento", rep.headcount["cte"], DOCX_1707["headcount_cte"])
    _cmp("Sócios", rep.headcount["socio"], DOCX_1707["headcount_soc"])
    _cmp("Δ vs semana anterior", rep.headcount.get("delta"), None)
    print("\n4) TERCEIROS / COMERCIAIS")
    _cmp("Vendidos pendentes de saída", rep.terceiros.get("vendidos_pendentes"), DOCX_1707["vendidos_pendentes"])
    _cmp("Em sociedade pendentes", rep.terceiros.get("sociedade_pendentes"), DOCX_1707["sociedade_pendentes"])
    _cmp("Terceiros na propriedade", rep.terceiros.get("terceiros_propriedade"), None)
    print(f"    painel comerciais: {rep.terceiros.get('painel')}")
    print("\n5) SAÍDAS")
    _cmp("Saídas na semana", rep.saidas["saidas_semana"], DOCX_1707["saidas_semana"])
    _cmp("Entradas na semana", rep.saidas["entradas_semana"], None)
    _cmp("Transferências internas", rep.saidas["transferencias_semana"], None)


def _parse_d(s: str) -> date:
    s = s.strip()
    if re.match(r"^\d{2}/\d{2}/\d{4}$", s):
        d, m, y = s.split("/"); return date(int(y), int(m), int(d))
    return date.fromisoformat(s)


MESES_PT = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
            "agosto", "setembro", "outubro", "novembro", "dezembro")


def _inicio_da_semana(fim: date) -> date:
    """Começo da janela = dia SEGUINTE ao último fechamento.

    Era `fim - 7` (sem argumento) e `fim - 14` (com um), e aí o dia do fechamento
    anterior caía nas DUAS semanas: rodando 04/09/2026 assim, a saída da INUSITADA
    DA PAO GRANDE (28/08, exatamente o fechamento anterior) foi contada de novo e a
    semana fechou com 9 saídas contra as 8 divulgadas. O orquestrador PGSemanal.py
    já fazia certo (`prev + 1`); quem rodava este script direto pegava a janela
    torta. O último fechamento sai do snapshot congelado ou do docx — o mais
    recente antes de `fim`."""
    refs = set()
    fp = BASES_DIR / "semanal_docx.json"
    if fp.exists():
        refs |= {w["ref"] for w in json.loads(fp.read_text(encoding="utf-8")) if w.get("ref")}
    if HIST_SNAPSHOTS.exists():
        refs |= {k for k in json.loads(HIST_SNAPSHOTS.read_text(encoding="utf-8")) if _is_iso(k)}
    ant = max((r for r in refs if r < fim.isoformat()), default=None)
    return date.fromisoformat(ant) + timedelta(days=1) if ant else fim - timedelta(days=6)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = sys.argv[1:]
    if len(args) >= 2:
        ini, fim = _parse_d(args[0]), _parse_d(args[1])
    else:
        fim = _parse_d(args[0]) if args else date.today()
        ini = _inicio_da_semana(fim)
    rep = build_report(ini, fim)
    print_report(rep)
    JSON_OUT.parent.mkdir(parents=True, exist_ok=True)
    JSON_OUT.write_text(json.dumps(asdict(rep), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n-> {JSON_OUT.name} gravado ({JSON_OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
