/* Plantel Haras Pao Grande — Movimentação.

   Sistema de fechamento mensal. O arquivo é IMPORTADO aqui (nada é puxado do
   Drive sozinho: versão de trabalho muda até o fechamento sair), lido no próprio
   navegador e processado contra o mês anterior. O código propõe; quem registra
   a movimentação é quem está fechando o mês.

   Dois formatos de arquivo entram:
     mapa Luxor  — tem as colunas PLANTEL HPG / PLANTEL EDUARDO. É a semente:
                   traz a atribuição Carla/Eduardo animal por animal, que não é
                   fórmula (a cota inteira vai pra um dos dois, e alguns não vão
                   pra nenhum) e por isso não pode ser calculada.
     arquivo do haras (CONTROLE_DE_PLANTEL) — o mês novo. A atribuição é herdada
                   do mês anterior; animal novo entra na fila pra ser atribuído.

   Escopo: movimentações = Carla + Eduardo · resumo contábil = só Carla. */
'use strict';

const MESES_PT = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez'];
const CLASSES_MOV = ['compra', 'embriao', 'venda', 'morte', 'doacao', 'reavaliacao',
                     'renome', 'sem_efeito'];
/* Movimentação que não condiz com a realidade (Arthur, 07/10/2026): sai da fila, não
   entra no resumo e fica listada na Conciliação com o motivo, para restaurar se for o
   caso. Não é classificação, por isso não está em CLASSES_MOV (o <select>); o banco
   aceita pela constraint plantel_mov_classe_ck (migration 20261007120000). */
const CLASSE_REMOVIDA = 'removida';
const removida = (mes, m) => (ST.decisoes[`${mes}|${m.chave}`] || {}).classe === CLASSE_REMOVIDA;
/* Mês aberto ou fechado. A verdade mora na tabela `plantel_mes_status` e é a
   MESMA que o banco consulta em `plantel_mes_fechado` — a tela não decide nada
   sozinha, só evita oferecer o que o RLS vai recusar.

   `FECHADO_ATE` sobrou como fallback do histórico: os meses anteriores a esta
   tela foram fechados fora dela, e criar linha pra eles seria inventar autor e
   data. Sem linha na tabela, vale o corte antigo. */
const FECHADO_ATE = '2026-07';
const mesFechado = m => !!m && (m in ST.statusMes ? ST.statusMes[m] : m <= FECHADO_ATE);
const ATRIB = {hpg: 'Carla', eduardo: 'Eduardo', nenhum: 'nenhum'};

/* As colunas são localizadas pelo RÓTULO do cabeçalho, não por índice fixo: a
   aba MOVIMENTAÇÕES começa na coluna B e o leitor descarta a coluna vazia da
   frente, então o mesmo campo tem índice diferente em cada aba — e um índice
   fixo passa a ler a coluna errada se o haras inserir uma coluna. */
const ALVOS = {
  qtde: ['QTDE'], letra: ['LETRA'], sufixo: ['SUFIXO'], nome: ['NOME'], sexo: ['SEXO'],
  categoria: ['CATEGORIA'], status: ['STATUS PLANTEL'], local: ['LOCAL'], mae: ['MAE'],
  pai: ['PAI'], nascimento: ['NASCIMENTO'], cota: ['COTAS'], socio: ['NOME SOCIO'],
  condicao: ['CONDICAO ATUAL'], valor: ['VALOR (R$)', 'VALOR 100%', 'VALOR'],
  comissao: ['COMISSAO', 'COMISS'], hpgCota: ['PLANTEL HPG'], edCota: ['PLANTEL EDUARDO'],
};

function idxDe(cab, alvos){
  for (const alvo of alvos) {
    const i = cab.findIndex(c => norm(c).startsWith(alvo));
    if (i >= 0) return i;
  }
  return -1;
}

function mapaColunas(cab){
  const ix = {};
  for (const [campo, alvos] of Object.entries(ALVOS)) ix[campo] = idxDe(cab, alvos);
  // o valor da parceria fica na coluna seguinte à da cota (PLANTEL HPG = cota, ao lado o valor)
  ix.hpgVal = ix.hpgCota >= 0 ? ix.hpgCota + 1 : -1;
  ix.edVal = ix.edCota >= 0 ? ix.edCota + 1 : -1;
  return ix;
}

/* colunas numéricas e de data, para formatar e ordenar certo */
const EH_NUM = r => /QTDE|IDADE|SAFRA|COTAS|PERIODO|VALOR|COMISS|PLANTEL HPG|PLANTEL EDUARDO/.test(norm(r));
const EH_DATA = r => /^DATA|NASCIMENTO/.test(norm(r));
const EH_PCT = r => /^COTAS|PLANTEL HPG|PLANTEL EDUARDO/.test(norm(r));
const EH_MOEDA = r => /VALOR|COMISS/.test(norm(r));

const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
/* SEMPRE com centavos: é dinheiro e é conferido contra a planilha da
   Controladoria, onde o confronto fecha na vírgula. Arredondar na exibição
   escondia diferença real — a baixa por morte/doação de maio/26 é R$ 28.773,50
   (R$ 4.148,50 da linha das receptoras mais R$ 24.625) e aparecia como
   R$ 28.774, batendo com o divulgado numa casa que não existe. */
const rs = v => (v == null || v === '' || isNaN(v)) ? '—'
  : (v < 0 ? '−' : '') + 'R$ ' + Math.abs(v).toLocaleString('pt-BR',
      {minimumFractionDigits: 2, maximumFractionDigits: 2});
const pct = v => (v == null || v === '' || isNaN(v)) ? '—'
  : (Number(v) * 100).toLocaleString('pt-BR',
      {minimumFractionDigits: 2, maximumFractionDigits: 2}) + '%';
const clsN = v => !v ? 'zero' : v > 0 ? 'pos' : 'neg';
const rotMes = m => m ? `${MESES_PT[+m.split('-')[1] - 1]}/${m.split('-')[0].slice(2)}` : '';
const norm = s => String(s == null ? '' : s).normalize('NFD').replace(/[̀-ͯ]/g, '')
  .replace(/\s+/g, ' ').trim().toUpperCase();
const num = v => { const n = Number(v); return isFinite(n) ? n : 0; };
/* identidade do animal: nome + letra (a coorte). Nome sozinho junta dois potros
   chamados "MACHO ..."; a letra separa. */
/* RECEPTORAS não é animal: é UMA linha agregada, e o número no nome é a
   CONTAGEM ("RECEPTORAS 166" em fev/26 vale 344.847,63; "RECEPTORAS 163" em
   mar/26 vale 338.460,65). Tratando o nome como identidade, a troca de número
   virava um animal saindo e outro entrando — em março, uma venda de R$ 344.848
   e uma compra de R$ 338.461, quando o que houve foram 3 receptoras a menos,
   R$ 6.387. A ponte por nome não salva: o log diz "ESTAVA RECEPTORAS 161",
   número que não bate com a linha do mês anterior. Chave fixa resolve. */
const RX_RECEPTORAS = /^RECEPTORAS(\s+\d+)?$/;
const ehLinhaReceptoras = nome => RX_RECEPTORAS.test(norm(nome));
const chaveCom = (l, ix) => ehLinhaReceptoras(l[ix.nome])
  ? 'PSEUDO:RECEPTORAS'
  : norm(l[ix.nome]) + '|' + norm(l[ix.letra]);
const chave = l => chaveCom(l, ST.meses[ST.mes] ? ST.meses[ST.mes].ix : {nome: 3, letra: 1});
const dataBR = v => {
  if (v == null || v === '') return '';
  if (v instanceof Date) return v.toLocaleDateString('pt-BR');
  const d = new Date(v);
  return isNaN(d) ? String(v) : d.toLocaleDateString('pt-BR');
};

/* ---- estado ---- */
const ST = {
  meses: {},        // 'AAAA-MM' -> {arquivo, linhas, log, ix}
  /* Não existe mais estado de atribuição: o dono de cada linha sai do próprio
     arquivo (ver donoDaLinha). O que havia aqui — atrib por mês, inferido por
     sufixo e a fila 'sugeridos' de confirmação — foi removido em 16/09/2026. */
  mes: null,
  disponiveis: [],  // meses que existem no bucket/tabela, sem estarem carregados
  statusMes: {},    // 'AAAA-MM' -> true quando FECHADO (ausente = corte histórico)
  decisoes: {},     // 'mes|chave' -> {classe, nota, autor}
  cancel: {},       // 'AAAA-MM' -> cancelamentos do financeiro {arquivos} | null (não importado)
  aba: 'plantel',
  sub: 'movimentacoes',
  ordem: {plantel: {col: null, dir: 1}, mov: {col: null, dir: 1}},
  /* filtro por coluna = LISTA de valores marcados (seleção múltipla), não texto */
  filtros: {plantel: {}, mov: {}},
  pop: null,        // {qual, col, busca, foco} — menu de filtro aberto
  ctx: {},          // por aba: base sem filtro + como ler o texto de cada coluna
  hc: undefined,    // série do headcount (aba Visualização de dados): undefined = não baixada
  /* aba Visualização de dados: locais somados (vazio = todos), contagem, anos
     desligados; linhas abertas ('tabela:LOCAL'), meses abertos e seções recolhidas */
  hcSel: {locais: new Set(['FAZENDA']), met: 'total', anosOff: new Set(), compor: 'local'},
  hcAbertos: new Set(), hcMesAberto: new Set(['media']), hcSecFechada: new Set(),
  hcCtx: null, hcChart: null,
  concAbertos: new Set(),  // Conciliação: linhas com o detalhamento aberto ('mes|tipo:chave')
  resumoAbertos: new Set(),  // Resumo contábil: linhas abertas por animal (rótulo da linha)
};

/* ---- sessão do hub ---- */
function hub(){ try { return window.parent.HUB || null; } catch (e) { return null; } }
function sb(){ const h = hub(); return h && h.sb; }
function eu(){ const h = hub(); return (h && h.email) || null; }

/* Ver a aba não é mexer nela: importar, classificar, lançar, limpar e
   fechar/reabrir o mês é só de quem está em plantel_editores (e do admin). Quem
   só vê não recebe os controles — a trava de verdade é a RLS
   (hub_plantel_editor); isto só evita oferecer botão que o banco recusaria.
   Mesma receita do checaEditor do comitê (assets/comite/deck.js). */
let souEditor = false;
async function checaEditor(){
  const h = hub();
  // demo offline não tem banco: tudo fica na memória da aba, então não há o que travar
  if (h && (h.role === 'admin' || h.offline)) { souEditor = true; return; }
  const c = sb(), email = eu();
  if (!c || !email) { souEditor = false; return; }
  try {
    const { data } = await c.from('plantel_editores').select('email').eq('email', email).maybeSingle();
    souEditor = !!data;
  } catch (e) { souEditor = false; }
}

/* Espaço sobrando é sujeira, não informação: o arquivo do haras é digitado à
   mão e jul/26 tem 'DA PAO GRANDE' (292 linhas) convivendo com 'DA PAO GRANDE '
   (15, espaço no fim). Como valor de texto, os dois são diferentes: viravam duas
   entradas na lista do filtro, e marcar uma deixava 15 animais de fora sem
   avisar. Limpar na ENTRADA resolve pra todo mundo de uma vez — filtro, chave do
   animal, agrupamento — em vez de cada consumidor lembrar de aparar. Data e
   número passam intactos. */
const limpaLinha = r => r.map(c => typeof c === 'string' ? c.replace(/\s+/g, ' ').trim() : c);

/* ================= leitura do arquivo ================= */
function lerArquivo(buf, nomeArquivo){
  const wb = XLSX.read(buf, {cellDates: true});
  const nomePl = wb.SheetNames.find(n => norm(n).startsWith('PLANTEL'));
  if (!nomePl) throw new Error('não achei a aba PLANTEL neste arquivo');

  // acha a linha de cabeçalho pelo próprio conteúdo (a planilha tem título e
  // linha de grupo antes dele, e isso já mudou de posição entre versões)
  const tudo = XLSX.utils.sheet_to_json(wb.Sheets[nomePl], {header: 1, defval: null, raw: true});
  const iCab = tudo.findIndex(r => r && r.some(c => norm(c) === 'NOME') && r.some(c => norm(c).startsWith('CATEGORIA')));
  if (iCab < 0) throw new Error('não achei o cabeçalho da aba PLANTEL (linha com NOME e CATEGORIA)');
  const cab = tudo[iCab];
  const ix = mapaColunas(cab);
  const linhas = tudo.slice(iCab + 1).filter(r => r && r[ix.nome]).map(limpaLinha);

  // log de ocorrências (só o arquivo do haras tem): PRODUTO / DATA / OCORRENCIA
  let log = [];
  const nomeMv = wb.SheetNames.find(n => norm(n).startsWith('MOVIMENTA'));
  if (nomeMv) {
    const m = XLSX.utils.sheet_to_json(wb.Sheets[nomeMv], {header: 1, defval: null, raw: true});
    const iC = m.findIndex(r => r && r.some(c => norm(c).startsWith('OCORRENCIA')));
    if (iC >= 0) {
      const c = m[iC];
      const iProd = idxDe(c, ['PRODUTO']), iData = idxDe(c, ['DATA']), iOc = idxDe(c, ['OCORRENCIA']);
      if (iProd >= 0 && iData >= 0 && iOc >= 0) {
        log = m.slice(iC + 1)
          .map(r => r && r[iProd] ? {r, data: dataDoLog(r[iData])} : null)
          .filter(x => x && x.data)
          .map(({r, data}) => ({produto: String(r[iProd]).trim(), data, ocorrencia: String(r[iOc] || '').trim()}));
      }
    }
  }
  return {arquivo: nomeArquivo, cab, ix, linhas, log, temSplit: ix.hpgCota >= 0};
}

/* Data da ocorrência na aba MOVIMENTAÇÕES. Toda linha da lista do haras tem de
   chegar ao hub (Arthur, 09/12/2026), e a coluna nem sempre vem como data: no
   arquivo de nov/26 o "VENDAS CANCELADAS PARA CAIO HENRIQUE..." do LATINO DA PAO
   GRANDE (CARLA), de 31/10/2026, está como o número 46326 (serial do Excel), e
   quatro embriões de jun/26 vêm como o texto "31/06/2026". O leitor só aceitava
   Date e essas linhas sumiam do log sem aviso. Serial vira data; texto
   dd/mm/aaaa também, com o dia limitado ao fim do mês (31/06 fica 30/06). */
function dataDoLog(v){
  if (v instanceof Date) return isNaN(v) ? null : v;
  if (typeof v === 'number' && v > 20000 && v < 80000) {
    const d = new Date(1899, 11, 30 + Math.floor(v));
    return isNaN(d) ? null : d;
  }
  const t = /^\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\s*$/.exec(v == null ? '' : String(v));
  if (!t) return null;
  const ano = +t[3], mes = +t[2], dia = +t[1];
  if (mes < 1 || mes > 12 || dia < 1) return null;
  return new Date(ano, mes - 1, Math.min(dia, new Date(ano, mes, 0).getDate()));
}

/* mês de referência: pelo nome do arquivo (MES_26 ou "(Jul 2026)"), senão pergunta */
function mesDoArquivo(nome){
  const n = norm(nome);
  const abr = {JAN: 1, FEV: 2, MAR: 3, ABR: 4, MAI: 5, JUN: 6, JUL: 7, AGO: 8, SET: 9, OUT: 10, NOV: 11, DEZ: 12};
  let m = /(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)[ _](\d{2,4})/.exec(n);
  if (m) {
    const ano = m[2].length === 2 ? '20' + m[2] : m[2];
    return `${ano}-${String(abr[m[1]]).padStart(2, '0')}`;
  }
  return null;
}

/* De quem é cada animal. Do arquivo quando ele traz o split (mapa do Luxor),
   senão herdada do mês anterior. Não achou nem um nem outro: SUGERE pelo sufixo
   e marca como sugestão — animal novo aparece na conciliação pra ser confirmado,
   porque a atribuição não é fórmula (no mapa a cota inteira vai pra um dos dois
   e há animal em nenhum dos dois). */
/* O mapa do Luxor NÃO é mais fonte de atribuição. Ele era, e em volta disso
   existia uma máquina inteira: gravar dono por animal e por mês, herdar do mês
   anterior, inferir por sufixo quando o mapa não cobria, e uma fila de
   'confirmar dono' na Conciliação. Tudo isso saiu em 16/09/2026 — o dono está
   NO ARQUIVO (ver donoDaLinha), e a regra reproduz a Carla de jul/26 no
   centavo. O mapa segue sendo importado só pelo Resumo Contábil divulgado, que
   é o número contra o qual os checks conferem. */

const mesAnterior = m => {
  if (!m) return null;
  let [a, mm] = m.split('-').map(Number);
  mm -= 1;
  if (!mm) { mm = 12; a -= 1; }
  return `${a}-${String(mm).padStart(2, '0')}`;
};

/* Patrimônio do animal no escopo pedido.
   cota × valor + comissão. A comissão entra porque é assim que o mapa do Luxor
   fecha: PRIMOROSA tem cota 50% de R$120.000 (=60.000) e comissão 5.100, e a
   coluna PLANTEL HPG dela é 65.100. Na soma de jul/2026 isso é a diferença entre
   15.942.120,21 (só cota×valor) e 15.970.552,71 — o saldo do Resumo Contábil
   liberado. */
/* De quem é a LINHA, lido do próprio arquivo do haras. Regra dada pelo Arthur
   em 16/09/2026, e ela dispensa mapa, coluna 'Dono' na tela e classificação
   manual — tudo que eu tinha montado em volta disso era rodeio:

     NOME com '(CARLA)' ou '(EDUARDO)'   manda. É o caso dos dois donos no MESMO
                                         animal, que o haras lança como duas
                                         linhas (LATINO DA PAO GRANDE (CARLA) e
                                         LATINO DA PAO GRANDE (EDUARDO)).
     SUFIXO 'DA PAO GRANDE' ou 'OUTRO'   Carla.
     qualquer outro sufixo ('- E xx%')   Eduardo.

   Conferido contra jul/2026: pela regra a Carla soma R$ 15.970.553, que é
   exatamente o saldo do Resumo Contábil divulgado — o mesmo número que o mapa
   dava, sem precisar do mapa. */
function donoDaLinha(l, ix){
  ix = ix || (ST.meses[ST.mes] && ST.meses[ST.mes].ix) || {};
  const nome = norm(l[ix.nome]);
  if (nome.includes('(CARLA)')) return 'hpg';
  if (nome.includes('(EDUARDO)')) return 'eduardo';
  const suf = norm(l[ix.sufixo]);
  return (suf === 'DA PAO GRANDE' || suf === 'OUTRO') ? 'hpg' : 'eduardo';
}

/* ---------- comissão conhecida do animal ----------

   Comissão é dado da COMPRA, não evento do mês: quando aparece, ela sempre
   existiu. O haras às vezes lança com atraso, e aí o nosso saldo fica abaixo do
   da Controladoria até o dia em que ele digita.

   Medido: a FEMEA ANTONELLA ELDORADO DAS POCOES DO YURI X IMPERIO SAPECADO foi
   comprada em out/2025 ("COMPRADO 50% A R$105.000,00 DE YURI SEMANSKY") e tem
   comissão em branco nos arquivos de dez/25 e jan/26 e R$ 8.925 no de fev/26. O
   mapa da Controladoria traz VALOR EM DEZ/2025 = 113.925, que é 0,5 × 210.000
   MAIS os 8.925 — ou seja, ela já contava desde dezembro. Sem herdar, o saldo de
   dez/25 e o de jan/26 nasciam R$ 8.925 abaixo do divulgado e a comissão
   aparecia em fevereiro como se fosse dinheiro novo.

   A herança só vale para animal que AINDA está no plantel: cota zerada é animal
   que saiu, e a comissão dele sai junto — herdar ali ressuscitaria valor de
   quem já foi baixado. E o mês que traz comissão própria manda nela, para que
   uma comissão realmente alterada não seja sobrescrita pelo passado. */
let _comisCache = null, _comisChave = '';
function comissoesConhecidas(){
  const chave = Object.keys(ST.meses).sort().join(',');
  if (_comisCache && _comisChave === chave) return _comisCache;
  const o = {};
  for (const m of Object.keys(ST.meses).sort()) {
    const d = ST.meses[m];
    for (const l of (d.linhas || [])) {
      const c = num(l[d.ix.comissao]);
      if (c) o[chaveCom(l, d.ix)] = c;
    }
  }
  _comisCache = o; _comisChave = chave;
  return o;
}
function comissaoDaLinha(l, ix){
  const c = num(l[ix.comissao]);
  if (c) return c;
  if (!num(l[ix.cota])) return 0;          // saiu do plantel: comissão sai junto
  const k = chaveCom(l, ix);
  return num(comissoesConhecidas()[k]);
}

function patr(l, escopo, ix, mes){
  ix = ix || (ST.meses[ST.mes] && ST.meses[ST.mes].ix) || {};
  const a = donoDaLinha(l, ix);
  if (escopo === 'hpg' && a !== 'hpg') return 0;
  if (escopo === 'eduardo' && a !== 'eduardo') return 0;
  /* 'carla_eduardo' não filtra nada de propósito: pela regra do sufixo TODA
     linha do arquivo é de um dos dois, então a soma dos dois é o arquivo
     inteiro. Antes existia um terceiro estado ('nenhum'), que era artefato de
     animal que o mapa não cobria — sem mapa, ele deixa de existir. */
  return num(l[ix.cota]) * num(l[ix.valor]) + comissaoDaLinha(l, ix);
}
/* O mesmo patrimônio na régua do FLUXO: cota × valor, sem comissão. É a base do
   check contra as movimentações do mês, porque comissão não é movimentação. */
function patrProp(l, escopo, ix){
  ix = ix || (ST.meses[ST.mes] && ST.meses[ST.mes].ix) || {};
  const a = donoDaLinha(l, ix);
  if (escopo === 'hpg' && a !== 'hpg') return 0;
  if (escopo === 'eduardo' && a !== 'eduardo') return 0;
  return num(l[ix.cota]) * num(l[ix.valor]);
}
/* Soma das cotas do mês, na mesma base das linhas efetivas que o patrimônio
   usa — senão o check compararia populações diferentes. */
function cotasMes(mes){
  const d = ST.meses[mes];
  if (!d) return 0;
  return linhasEfetivas(mes).reduce((s, l) => s + num(l[d.ix.cota]), 0);
}

/* Linhas do mês já descontando o que foi editado DEPOIS do fim do mês. O arquivo
   do haras é editado durante o mês seguinte, então a mesma planilha contém o
   fechamento e o começo do mês novo; para o animal tocado depois do dia 31 vale
   a linha do mês anterior. Estoque e movimentação usam esta mesma base, senão o
   check "inicial + movimentações = final" não fecha.

   A janela é só o MÊS SEGUINTE, porque é esse o período em que o haras ainda
   mexe no arquivo. Data mais longe que isso é erro de digitação e não pode
   segurar a linha: o OASIS DA PAO GRANDE tem, no arquivo de fevereiro, a
   ocorrência "VENDA DE 5% PARA RAPHAEL BERTOLINI CANCELADA - MUDOU A % DE 37,5
   PARA 42,5%" datada de 09/11/2026 — nove meses à frente. Com a janela aberta,
   a linha de fevereiro ficava congelada em janeiro e os R$ 1.500 caíam em
   março; a Controladoria lança em fevereiro, que é onde o valor mudou. */
function limitePosterior(mes){
  const ano = +mes.slice(0, 4), m = +mes.slice(5, 7);
  return {
    fim: new Date(ano, m, 0, 23, 59, 59),              // último dia do mês
    janela: new Date(ano, m + 1, 0, 23, 59, 59),       // último dia do mês seguinte
  };
}
function posterioresDoMes(mes){
  const d = ST.meses[mes];
  if (!d) return {};
  const {fim, janela} = limitePosterior(mes);
  const o = {};
  for (const x of d.log || []) {
    const dt = x.data instanceof Date ? x.data : new Date(x.data);
    if (dt > fim && dt <= janela) (o[norm(x.produto)] = o[norm(x.produto)] || []).push({...x, data: dt});
  }
  return o;
}

/* Animais com movimentação REMOVIDA no mês (a chave da linha, sem o sufixo do evento).
   Remover diz que o que a planilha mostrou não aconteceu: o animal fica no mês com a
   linha do mês anterior. Sem isso a remoção tirava só a ficha e o plantel seguia com
   o valor errado — RELIQUIA DA TERRA BRAVA, set/2026: a planilha zerou o valor (50%
   de R$ 15.600) e o estoque ficava zerado mesmo com a movimentação removida. */
function chavesRemovidas(mes){
  const pre = mes + '|', out = new Set();
  for (const [k, d] of Object.entries(ST.decisoes))
    if (d && d.classe === CLASSE_REMOVIDA && k.startsWith(pre)) out.add(k.slice(pre.length).split('#')[0]);
  return out;
}

/* Saída que o haras lançou no log e no STATUS mas esqueceu de zerar na COTA.
   MESTRE DA PAO GRANDE (EDUARDO), out/26: "ALTEROU O STATUS ... VENDIDO E ENTREGUE
   ... ALTEROU A PORCENTAGEM ESTAVA 50% PASSOU A SER 0,0%", status VENDIDO E
   ENTREGUE e cota 50% na planilha. A linha gêmea (CARLA), mesma ocorrência, veio
   zerada. Sem isto os R$ 15.000 do Eduardo seguiam no saldo e a venda não aparecia.
   Pede as DUAS coisas, porque o status sozinho engana: a RELIQUIA DA TERRA BRAVA
   teve a venda cancelada em 31/08/2026, a cota voltou a 50% e o status ficou
   parado em VENDIDO E ENTREGUE. Vale a última ocorrência de cota até o fim do mês.
   A planilha não muda: a linha corrigida é cópia, e `_orig` guarda a do arquivo
   (os checks descontam a diferença, ver subChecks). */
const STATUS_SAIU = /^(VENDIDO E ENTREGUE|DOADO|OBITO)$/;
const RX_COTA_FIM = /(?:PASSOU\s+A\s+SER|PASSOU\s+PARA|PARA)\s*(\d+(?:[,.]\d+)?)\s*%|\b(ZEROU|ZERADA)\b/g;
function cotaFinalDoLog(oc){
  let fim = null;
  for (const m of oc.matchAll(RX_COTA_FIM)) fim = m[2] ? 0 : _num(m[1]) / 100;
  return fim;
}
const _linhasCorrigidas = new WeakMap();
function linhasDoArquivo(mes){
  const d = ST.meses[mes];
  if (!d) return [];
  if (_linhasCorrigidas.has(d)) return _linhasCorrigidas.get(d);
  const {fim} = limitePosterior(mes);
  const ultima = {};
  for (const x of d.log || []) {
    const dt = x.data instanceof Date ? x.data : new Date(x.data);
    if (dt > fim) continue;
    const c = cotaFinalDoLog(norm(x.ocorrencia));
    if (c == null) continue;
    const k = norm(x.produto);
    if (!ultima[k] || dt >= ultima[k].dt) ultima[k] = {dt, c};
  }
  const out = d.linhas.map(l => {
    if (!num(l[d.ix.cota]) || !STATUS_SAIU.test(norm(l[d.ix.status]))) return l;
    const u = ultima[norm(l[d.ix.nome])];
    if (!u || u.c !== 0) return l;
    const c = l.slice();
    c[d.ix.cota] = 0;
    c._orig = l;
    return c;
  });
  _linhasCorrigidas.set(d, out);
  return out;
}

/* Animal fora do plantel que o haras não zerou na planilha (Arthur, 23/11/2026:
   "falha gravíssima"). VENDIDO / VENDIDO E ENTREGUE / VENDIDO PENDENTE (DE)
   SAIDA, OBITO, DOADO e DE TERCEIRO têm cota 0 e valor 0 — é assim em quase
   todas essas linhas de dez/25 a out/26. As exceções são erro de digitação e
   passavam caladas:
   - cota zerada e VALOR cheio: set/26 trouxe MUSICA (R$ 250.000), LIDER
     (R$ 200.000), PEDRITA ×2, PORTINARI, PROSPERO e MELISSA; dez/25 a abr/26, as
     duas LAMBADA X DAMASCO (R$ 24.000). Não mexe no saldo (cota × valor = 0), mas
     a planilha está errada e o haras tem de corrigir;
   - COTA cheia: PARADIGMA NADIA DA PAO GRANDE, 1ª versão de out/26, VENDIDO
     PENDENTE SAIDA com 50% de R$ 24.000. Essa segura R$ 12.000 no saldo e a venda
     não aparece.
   Lê o arquivo como veio (a linha corrigida pelo log guarda o original em
   `_orig`): o que se aponta é o que o haras tem de arrumar. Só aponta, não
   corrige — a correção sem ocorrência que a explique seria chute. */
const STATUS_FORA = /^(VENDID|OBITO|DOAD|DE TERCEIRO)/;
const _semZerar = new WeakMap();
function foraSemZerar(mes){
  const d = ST.meses[mes];
  if (!d) return new Map();
  if (_semZerar.has(d)) return _semZerar.get(d);
  const out = new Map();
  for (const l of d.linhas) {
    if (!STATUS_FORA.test(norm(l[d.ix.status]))) continue;
    const cota = num(l[d.ix.cota]), valor = num(l[d.ix.valor]);
    if (cota || valor) out.set(chaveCom(l, d.ix), {nome: l[d.ix.nome], status: l[d.ix.status], cota, valor});
  }
  _semZerar.set(d, out);
  return out;
}
const txtSemZerar = x => [x.cota ? `cota ${pct(x.cota)}` : '', x.valor ? `valor ${rs(x.valor)}` : '']
  .filter(Boolean).join(' e ');

/* As linhas que valem no mês, cada uma com o seu ix (o layout de colunas muda de
   arquivo pra arquivo, e a linha pode vir do mês anterior):
   - tocada por ocorrência POSTERIOR ao mês: a linha do arquivo anterior, como antes;
   - com movimentação removida: a linha EFETIVA do mês anterior (a remoção do mês
     passado continua valendo), e quem só "entrou" ou só "saiu" volta ao que era. */
function paresEfetivos(mes){
  const d = ST.meses[mes];
  if (!d) return [];
  const pares = linhasDoArquivo(mes).map(l => ({l, ix: d.ix}));
  const ant = ST.meses[mesAnterior(mes)];
  const pos = posterioresDoMes(mes), rem = chavesRemovidas(mes);
  if (!ant || (!Object.keys(pos).length && !rem.size)) return pares;
  const doArquivoAnt = {};
  for (const l of linhasDoArquivo(mesAnterior(mes))) doArquivoAnt[chaveCom(l, ant.ix)] = {l, ix: ant.ix};
  const efetivaAnt = {};
  if (rem.size) for (const par of paresEfetivos(mesAnterior(mes))) efetivaAnt[chaveCom(par.l, par.ix)] = par;
  const out = [], vistas = new Set();
  for (const par of pares) {
    const k = chaveCom(par.l, par.ix);
    vistas.add(k);
    if (rem.has(k)) { if (efetivaAnt[k]) out.push(efetivaAnt[k]); continue; }
    if (pos[norm(par.l[par.ix.nome])] && doArquivoAnt[k]) { out.push(doArquivoAnt[k]); continue; }
    out.push(par);   // sem linha anterior, fica a do arquivo
  }
  for (const k of rem) if (!vistas.has(k) && efetivaAnt[k]) out.push(efetivaAnt[k]);
  return out;
}
const linhasEfetivas = mes => paresEfetivos(mes).map(par => par.l);
const linhasEfetivasIx = mes => paresEfetivos(mes);

const patrMes = (mes, escopo) =>
  linhasEfetivasIx(mes).reduce((s, par) => s + patr(par.l, escopo, par.ix, mes), 0);
const patrMesProp = (mes, escopo) =>
  linhasEfetivasIx(mes).reduce((s, par) => s + patrProp(par.l, escopo, par.ix), 0);

/* ================= movimentação do mês ================= */
/* Nome antigo dentro da ocorrência de renome. O haras escreve de duas formas —
   "MUDOU O NOME - ESTAVA X" e "MUDOU DE NOME - ERA X E FICOU Y" — e a regra só
   conhecia a primeira. As 8 ocorrências com "ERA" viravam DOIS animais: o de
   nome velho sumindo e o de nome novo aparecendo. Em jun/26 isso fabricou uma
   venda de −R$ 45.000 e uma compra de +R$ 45.000 da PERSIA DA PAO GRANDE, que
   só trocou de nome. Medido contra os 156 renomes de jan a jul/2026: a regra
   antiga resolvia 148, esta resolve os 156. */
const RX_ESTAVA = /(?:ESTAVA|ERA)\s+(?:COMO\s+)?"?(.+?)"?(?=\s+-\s+(?:MUDOU|TINHA|FOI|PASSOU|ADICAO|ERA|E\s)|\s+(?:PASSOU|E\s+FICOU|E\s+PASSOU|FICOU)\s|$)/;

/* O nascimento às vezes vem sem o "ESTAVA": "NASCEU - <nome antigo> - MUDOU A
   CATEGORIA PARA POTRA". Sem ler essa forma, a FEMEA FADA DA PAO GRANDE X
   PALHACO PORTEIRA AZUL 27/04/2025 RECEP 14 virava dois animais em março/26 —
   o velho sumindo (baixa de R$ 40.000 sugerida como venda) e o novo aparecendo
   zerado — e o "MORREU" do dia 28 nunca chegava à linha. A Controladoria lança
   os R$ 40.000 em baixa por morte. */
const RX_NASCEU_ERA = /^NASCEU\s*-\s*(.+?)\s*-\s*MUDOU\s+A\s+CATEGORIA/;
const nomeAntigoDoLog = o => {
  const m = RX_ESTAVA.exec(o);
  if (m) return m[1];
  const n = RX_NASCEU_ERA.exec(o);
  return n ? n[1] : null;
};

/* Nome NOVO dentro da ocorrência. Só serve quando o haras lança o renome na linha
   do nome ANTIGO — out/26, dois potros: "ALTEROU O NOME, ESTAVA BELA Q-MARCHA X
   ENCANTADO DA AGROTEXAS 04/10/2025 RECEP 453 - PASSOU A SER QUEBELO DA PAO
   GRANDE." com produto = o nome antigo. A regra tomava o produto como nome novo,
   achava esse nome no mês anterior e desistia ("convivem"): o QUEBELO virava
   venda de −R$ 45.000 do nome velho e compra de +R$ 22.500 do novo, quando o mês
   teve um renome e a venda de 50% no leilão (−R$ 22.500). */
const RX_NOVO_NOME = /(?:PASSOU\s+A\s+SER|PASSOU\s+A\s+SE\s+CHAMAR|E\s+FICOU|FICOU)\s+(?:COMO\s+)?"?(.+?)"?\.?\s*$/;

function tipoLog(oc){
  const o = norm(oc);
  if (/MUDOU DE NOME|MUDOU O NOME|ALTEROU O NOME|TROCOU O NOME|ADICAO DE SUFIXO/.test(o)) return 'nome';
  if (/NASCEU/.test(o) && /(ESTAVA|MUDOU A CATEGORIA)/.test(o)) return 'nome';
  if (/MUDOU O LOCAL|MUDOU DE LOCAL|FOI PARA O CENTRO DE TREINAMENTO|SAIU DO HARAS|CHEGOU (NO|AO) HARAS|ARRENDAMENTO/.test(o)) return 'local';
  return 'financeira';
}

function movimentacaoDoMes(mes){
  const d = ST.meses[mes], ant = ST.meses[mesAnterior(mes)];
  if (!d) return null;
  const ix = d.ix, ixA = ant ? ant.ix : ix;
  /* O arquivo do haras segue sendo editado durante o mês seguinte: a cópia de
     trabalho de setembro/2026 já trazia 15 ocorrências de 01/09 (13 doações pro
     Mato Grosso), que zeram cota e valor. Sem separar isso, o fechamento de
     agosto nasce com R$ 241 mil de baixa que aconteceu em setembro. Animal
     tocado por ocorrência POSTERIOR ao mês fica com o valor do mês anterior e
     aparece na conciliação — não some calado. */
  const posteriores = posterioresDoMes(mes);
  // com o dono vindo do arquivo, TODA linha é de um dos dois — não existe mais
  // animal fora de escopo, que era artefato de mapa incompleto
  const noEscopo = () => true;

  /* `ord` é a posição da ocorrência na aba MOVIMENTAÇÕES do arquivo: é por ela
     que a lista sai ordenada (ver o fim desta função). */
  const log = (d.log || []).map((x, ord) => ({...x, ord})).filter(x => {
    const dt = x.data instanceof Date ? x.data : new Date(x.data);
    return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}` === mes;
  }).map(x => ({...x, tipo: tipoLog(x.ocorrencia)}));

  /* O log é agrupado pela MESMA identidade das linhas: sem isto, a ocorrência
     de junho ficava sob "RECEPTORAS 124" (nome antigo) e a linha do mês era
     "RECEPTORAS 121", então o motor não achava o log e não via o DEVOLUÇÃO. */
  const chaveLog = produto => ehLinhaReceptoras(produto) ? 'PSEUDO:RECEPTORAS' : norm(produto);
  const logPorNome = {};
  for (const x of log) (logPorNome[chaveLog(x.produto)] = logPorNome[chaveLog(x.produto)] || []).push(x);
  /* O log do arquivo é cumulativo: traz a vida inteira do animal, não só o mês.
     A tela usa o recorte do mês, mas a regra de cancelamento precisa do
     histórico (a venda cancelada pode ser de anos atrás). */
  const histPorNome = {};
  for (const x of (d.log || [])) {
    const k = chaveLog(x.produto);
    (histPorNome[k] = histPorNome[k] || []).push(
      {...x, data: x.data instanceof Date ? x.data : new Date(x.data)});
  }

  // pontes de identidade: nome antigo -> chave nova (só quando a antiga sumiu)
  const idxAnt = {}, idxAtual = {};
  const efetAnt = ant ? linhasEfetivasIx(mesAnterior(mes)) : [];
  const efet = linhasEfetivasIx(mes);
  for (const par of efetAnt) idxAnt[norm(par.l[par.ix.nome])] = chaveCom(par.l, par.ix);
  for (const par of efet) idxAtual[norm(par.l[par.ix.nome])] = chaveCom(par.l, par.ix);
  const achaNome = (nome, idx) => {
    if (idx[nome]) return idx[nome];
    if (nome.length < 25) return null;
    const c = [...new Set(Object.entries(idx)
      .filter(([n]) => n.startsWith(nome.slice(0, 25)) || nome.startsWith(n.slice(0, 25)))
      .map(([, k]) => k))];
    return c.length === 1 ? c[0] : null;
  };
  const ponte = {}, renomes = [];
  for (const x of log) {
    if (x.tipo !== 'nome') continue;
    const oc = norm(x.ocorrencia);
    const bruto = nomeAntigoDoLog(oc);
    if (!bruto) continue;
    const antigo = norm(bruto);
    let novo = norm(x.produto);
    if (novo === antigo) {   // lançado sob o nome antigo: o novo vem no texto
      const p = RX_NOVO_NOME.exec(oc);
      if (!p) continue;
      novo = norm(p[1]);
    }
    const kOld = achaNome(antigo, idxAnt), kNew = achaNome(novo, idxAtual);
    if (!kOld || !kNew || kOld === kNew) continue;
    if (idxAtual[antigo] || (ant && idxAnt[novo])) continue;  // convivem: não é renome
    ponte[kOld] = kNew;
    renomes.push({de: antigo, para: novo, data: x.data, chave: kNew, item: x});
  }

  /* chave nova -> chave antiga, pra achar o dono do mês anterior de quem foi
     renomeado. Sem isto o animal renomeado entra como se tivesse aparecido do
     nada no escopo da Carla: RECEPTORAS 121->120 sozinho inflava o fluxo de
     julho em R$ 248.910, e o total em R$ 448.984. */
  const ponteInv = {};
  for (const [kOld, kNew] of Object.entries(ponte)) ponteInv[kNew] = kOld;

  /* A abertura sai das linhas EFETIVAS do mês anterior, não do arquivo cru: o
     fechamento de fevereiro já trazia ocorrência de março (OASIS DA PAO GRANDE,
     cota 37,5% -> 42,5%), então o estoque de fevereiro valia a linha de janeiro
     enquanto a abertura de março valia a de fevereiro — R$ 1.500 de fluxo que
     nunca aparecia em movimentação nenhuma. */
  /* Duas linhas com a MESMA chave (nome + letra) são animais DIFERENTES com o
     mesmo nome: o EMBRIAO A COLETAR - FETICHE CAR X MAJESTOSO ELFAR de nov/26 são
     dois embriões, 25% cada, comprados de dois vendedores (R$ 45.000 cada; linhas
     407 e 408 da aba MOVIMENTAÇÕES). O mapa guardava só a última, a fila via um
     embrião e o check "Plantel da Carla = inicial + movimentações" acusava
     R$ 45.000 — o plantel soma os dois. Agora a segunda vira `chave~2` (a
     terceira `~3`...), na ordem do arquivo, nos dois meses. */
  const gemeos = {};   // chave -> quantos animais têm esse nome no mês (o maior dos dois meses)
  const mapa = (pares) => {
    const o = {}, n = {};
    for (const par of pares) {
      const k = chaveCom(par.l, par.ix), kk = ponte[k] || k;
      // a linha agregada das receptoras tem regra própria (pernasDasReceptoras)
      if (kk === 'PSEUDO:RECEPTORAS') { o[kk] = par; continue; }
      n[kk] = (n[kk] || 0) + 1;
      o[n[kk] === 1 ? kk : `${kk}~${n[kk]}`] = par;
    }
    for (const [kk, q] of Object.entries(n)) if (q > 1) gemeos[kk] = Math.max(gemeos[kk] || 0, q);
    return o;
  };
  const A = ant ? mapa(efetAnt) : {};
  const B = mapa(efet);

  const movs = [];
  for (const k of new Set([...Object.keys(A), ...Object.keys(B)])) {
    const pa = A[k], pb = B[k];
    const a = pa ? pa.l : null, b = pb ? pb.l : null;
    const ixa = pa ? pa.ix : ixA, ixb = pb ? pb.ix : ix;
    const q0 = a ? num(a[ixa.cota]) : 0, q1 = b ? num(b[ixb.cota]) : 0;
    const v0 = a ? num(a[ixa.valor]) : 0, v1 = b ? num(b[ixb.valor]) : 0;
    // patrimônio na MESMA régua do resumo: cota × valor + comissão
    /* A régua da MOVIMENTAÇÃO é cota × valor, sem comissão. Comissão não tem
       linha no Resumo Contábil — não é compra, nem venda, nem baixa — então
       variação dela não pode virar movimentação de causa nenhuma. Ela compõe o
       saldo (o divulgado de jul/26 é R$ 15.970.552,71, que só fecha com ela) e
       tem check próprio contra o arquivo do haras.
       O caso real: a FEMEA ANTONELLA ELDORADO ... X IMPERIO SAPECADO tem cota e
       valor idênticos em jan e fev/26 e comissão vazia em janeiro, R$ 8.925 em
       fevereiro — o haras lançou a comissão da compra de out/2025 com atraso. A
       Controladoria já contava desde dez/25. Isso é correção de base, e como
       movimentação virava R$ 8.925 sem causa no fechamento de fevereiro.
       Desde COMISSAO_DESDE a comissão da linha ENTRA na movimentação dela (ver
       `dCom` no fim do laço): compra leva a comissão paga, venda leva a que sai. */
    const p0 = a ? q0 * v0 : 0;
    const p1 = b ? q1 * v1 : 0;
    const comMes = mes >= COMISSAO_DESDE;
    const c0 = comMes && a ? comissaoDaLinha(a, ixa) : 0;
    const c1 = comMes && b ? comissaoDaLinha(b, ixb) : 0;
    const dCom = +(c1 - c0).toFixed(2);
    const nomeAtual = b ? norm(b[ixb.nome]) : (a ? norm(a[ixa.nome]) : '');
    const posterior = posteriores[nomeAtual] || null;
    const ren = renomes.find(r => r.chave === k);
    const stA = a ? norm(a[ixa.status]) : '', stB = b ? norm(b[ixb.status]) : '';
    const loA = a ? norm(a[ixa.local]) : '', loB = b ? norm(b[ixb.local]) : '';
    const mudouStatus = a && b && stA !== stB;
    const mudouLocal = a && b && loA !== loB;
    /* Nascimento: o embrião vira POTRO/POTRA com o mesmo nome, cota e valor, então
       nada acima mudava e o nascimento sumia (os dois de 17/09/2026: GABRIELA ELFAR X
       IMPERIO SAPECADO e BELA Q-MARCHA X ENCANTADO). Entra sem efeito no patrimônio. */
    const caA = a ? norm(a[ixa.categoria]) : '', caB = b ? norm(b[ixb.categoria]) : '';
    const nasceu = a && b && caA !== caB && /EMBRI/.test(caA);
    const trocouDono = !!(a && b && donoDaLinha(a, ixa) !== donoDaLinha(b, ixb));
    /* Receptoras: a QUANTIDADE está no nome e o valor é do conjunto. Em out/26 (V6)
       o nome foi de RECEPTORAS 120 para 123, o log diz "COMPRA DE 3 RECEPTORAS" e o
       valor ficou em R$ 248.910,21 — sem Δ, a linha era pulada e a compra sumia.
       Mudou a quantidade ou tem ocorrência no mês: entra na fila. */
    const ehRecep = k === 'PSEUDO:RECEPTORAS';
    const qtdRecep = (l, ixl) => {
      const r = l && /^RECEPTORAS\s+(\d+)/.exec(norm(l[ixl.nome]));
      return r ? Number(r[1]) : null;
    };
    const nRecep = ehRecep ? [qtdRecep(a, ixa), qtdRecep(b, ixb)] : null;
    const mexeuRecep = !!(ehRecep && (nRecep[0] !== nRecep[1] || (logPorNome[k] || []).length));
    /* Cota 0 nos dois meses: o animal não é nosso em nenhum dos dois e nada do que
       mude nele mexe no patrimônio. A MELISSA DA PAO GRANDE (vendida em set/26) veio
       no V6 de out/26 com o valor zerado — o haras corrigindo a planilha — e virava
       "reavaliação" de R$ 0 que não existiu. */
    if (!q0 && !q1 && !ehRecep) continue;
    const linha = b || a, ixL = b ? ixb : ixa;
    let itensLog = logPorNome[chaveLog(linha[ixL.nome])]
      || (ren ? logPorNome[chaveLog(ren.para)] : []) || [];
    /* renome lançado sob o nome antigo fica fora do log do nome novo; sem ele a
       ficha não mostra que o animal trocou de nome */
    if (ren && ren.item && !itensLog.includes(ren.item)) {
      itensLog = [...itensLog, ren.item].sort((x, y) => new Date(x.data) - new Date(y.data));
    }
    /* animais de mesmo nome (ver `gemeos`): o log é por nome, então cada um levaria
       as ocorrências de todos. Vindo uma por animal, vai uma para cada, na ordem do
       arquivo; vindo outra conta, ficam todas com o primeiro, sem repetir. */
    const gem = /^(.*)~(\d+)$/.exec(k), baseGem = gem ? gem[1] : k;
    if (gemeos[baseGem]) {
      const iGem = gem ? +gem[2] - 1 : 0;
      const ord = [...itensLog].sort((x, y) => (x.ord ?? 0) - (y.ord ?? 0));
      itensLog = ord.length === gemeos[baseGem] ? [ord[iGem]] : iGem ? [] : itensLog;
    }
    /* eventos do log na ordem em que aconteceram (ver eventosEmOrdem): só para
       animal que já era nosso, com valor, nos dois meses — entrada e saída do
       plantel seguem pelo sugere() */
    const cad = mes >= EVENTOS_DESDE && a && b && q0 > 0 && v0 > 0 && !ehRecep
      ? eventosEmOrdem(itensLog, q0, v0, q1) : null;
    // eventos que se anulam (50% -> 100% -> 50%) não deixam o animal sumir do mês
    if (Math.abs(p1 - p0) < 0.01 && Math.abs(dCom) < 0.01 && !ren && !mudouStatus && !mudouLocal
        && !nasceu && !trocouDono && !mexeuRecep && a && b && !(cad && cad.evs.length)) continue;

    const dono = donoDaLinha(linha, ixL);
    const donoAnt = a ? donoDaLinha(a, ixa) : dono;
    /* Trocar de dono MOVE patrimônio: animal que era da Carla e virou 'nenhum'
       sai do saldo dela mesmo sem venda registrada. Sem isto o check de julho
       acusava R$ 60 mil de diferença entre estoque e fluxo. */
    const noEsc = (dn, v) => dn === 'hpg' ? v : 0;
    const emCE = dn => ['hpg', 'eduardo'].includes(dn);
    const deltaCarla = +(noEsc(dono, p1) - noEsc(donoAnt, p0)).toFixed(2);
    const deltaCE = +((emCE(dono) ? p1 : 0) - (emCE(donoAnt) ? p0 : 0)).toFixed(2);
    const comum = {
      /* `chave` é sobrescrita nos eventos (`k#1`, `k#1r`, `k#resto`), e quem
         precisa saber que as duas são do MESMO animal fica sem saber. Cota é um
         desses casos: ela vale por linha, não por evento. */
      chave: k, chave_linha: k, linha, nome: linha[ixL.nome], sufixo: linha[ixL.sufixo],
      categoria: linha[ixL.categoria], status: linha[ixL.status], dono,
      cota_ant: q0, cota_atual: q1, valor_ant: v0, valor_atual: v1,
      patr_ant: p0, patr_atual: p1,
      entrou: !a, saiu: !b, renome: ren || null,
      dono_ant: donoAnt,
      mudou_dono: donoAnt !== dono ? [donoAnt, dono] : null,
      mudou_status: mudouStatus ? [a[ixa.status], b[ixb.status]] : null,
      mudou_local: mudouLocal ? [a[ixa.local], b[ixb.local]] : null,
      mudou_categoria: nasceu ? [a[ixa.categoria], b[ixb.categoria]] : null,
      qtd_recep: ehRecep && nRecep[0] !== nRecep[1] ? nRecep : null,
      posterior, no_escopo: noEscopo(linha),
    };
    /* proporção do delta que cabe a cada escopo, para repartir evento a evento
       sem recalcular dono */
    const fatiaCarla = (p1 - p0) ? deltaCarla / (p1 - p0) : (dono === 'hpg' ? 1 : 0);
    const fatiaCE = (p1 - p0) ? deltaCE / (p1 - p0) : (emCE(dono) ? 1 : 0);
    const empurra = (chave, delta, sugestao, log, rotulo, extra) => movs.push({
      ...comum, chave, delta: +delta.toFixed(2),
      delta_carla: +(delta * fatiaCarla).toFixed(2),
      delta_ce: +(delta * fatiaCE).toFixed(2),
      sugestao, log, evento: rotulo || null, ...(extra || {}),
    });

    /* Um movimento por EVENTO do log, quando o log explica a variação inteira.
       Sem isso o mês virava um número líquido só: o PLATAO de abril, que teve
       compra de 25% por R$ 40K e venda de 5%, aparecia como uma compra de
       R$ 10.000 — e a Controladoria lança os dois eventos e a reavaliação da
       diferença entre preço e valor de cota. A soma dos eventos é sempre o
       delta do mês; a decomposição reparte, não cria. */
    const hist = histPorNome[chaveLog(linha[ixL.nome])] || [];
    /* A linha agregada das receptoras tem regra própria e vem antes da
       decomposição por cota: ela não tem cota que mexa, o que muda é o VALOR do
       conjunto, e o mês costuma trazer as duas pernas na mesma linha. */
    const recep = ehLinhaReceptoras(linha[ixL.nome])
      ? pernasDasReceptoras(itensLog, p1 - p0) : null;
    /* desde EVENTOS_DESDE: a corrente do log em ordem, sempre que ela dá mais de
       um movimento. Um movimento só segue pelo caminho de antes (sugere()), que
       conhece status, categoria e histórico, e mantém a chave da linha. */
    const pelaOrdem = cad ? movsDaCorrente(cad, k, hist, p0, p1, itensLog) : [];
    const evs = eventosDoMes(itensLog, q0, q1, v1 || v0);
    const inicio = movs.length;
    if (recep) {
      recep.forEach((perna, i) =>
        empurra(`${k}#r${i + 1}`, perna.valor, perna.classe, [perna.item], perna.rotulo));
    } else if (pelaOrdem.length > 1) {
      for (const x of pelaOrdem) empurra(x.chave, x.delta, x.classe, x.log, x.rotulo, x.extra);
    } else if (evs && evs.length) {
      let somado = 0;
      evs.forEach((e, i) => {
        const cls = classeDoEvento(e, hist, false);
        const compra = e.dCota > 0;
        const umLog = [{data: e.data, ocorrencia: e.texto, ord: e.ord}];
        if (cls === 'compra' && e.preco && compra) {   // compra cancelada (cota sai) não tem preço pago
          /* compra entra pelo PREÇO PAGO; a diferença contra o valor da fatia é
             reavaliação — 40.000 pagos por 12.500 de cota são compra 40.000 e
             reavaliação −27.500, que somam os mesmos +12.500 do patrimônio */
          empurra(`${k}#${i + 1}`, e.preco, 'compra', umLog, 'compra pelo preço pago');
          somado += e.preco;
          const ajuste = e.valorFatia - e.preco;
          if (Math.abs(ajuste) >= 1) {
            empurra(`${k}#${i + 1}r`, ajuste, 'reavaliacao', umLog,
                    'diferença entre o preço pago e o valor de cota');
            somado += ajuste;
          }
        } else {
          empurra(`${k}#${i + 1}`, e.valorFatia, cls, umLog, null);
          somado += e.valorFatia;
        }
      });
      // o que os eventos não explicam (valor unitário que mudou no mesmo mês)
      const resto = (p1 - p0) - somado;
      if (Math.abs(resto) >= 1) empurra(`${k}#resto`, resto, 'reavaliacao', itensLog,
                                        'variação de valor não explicada pelos eventos');
    } else {
      empurra(k, p1 - p0,
        sugere({q0, q1, v0, v1, p0, p1, ren, entrou: !a, saiu: !b, status: stB || stA,
                categoria: norm(linha[ixL.categoria]), itensLog,
                historico: histPorNome[chaveLog(linha[ixL.nome])] || [],
                receptoras: ehLinhaReceptoras(linha[ixL.nome])}),
        itensLog, null);
    }
    /* Comissão (Arthur, 18/12/2026): o saldo do resumo é cota × valor + comissão,
       então a variação da comissão tem de estar numa movimentação, senão as linhas
       do resumo não fecham no saldo final. Em nov/26 a FARADIBA SAPECADO entrou com
       R$ 500.000 + R$ 42.500 de comissão do leilão e cada EMBRIAO A COLETAR -
       FETICHE CAR X MAJESTOSO ELFAR com R$ 45.000 + R$ 3.825, e o resumo mostrava
       só os 500.000 e os 45.000. A comissão vai para o movimento do mesmo sentido
       (compra que entra, venda que sai); não havendo, para o último do animal. */
    if (Math.abs(dCom) >= 0.01) {
      const meus = movs.slice(inicio);
      const alvo = meus.find(x => Math.sign(x.delta) === Math.sign(dCom)) || meus[meus.length - 1];
      if (alvo) {
        alvo.delta = +(alvo.delta + dCom).toFixed(2);
        alvo.delta_carla = +(alvo.delta_carla + noEsc(dono, c1) - noEsc(donoAnt, c0)).toFixed(2);
        alvo.delta_ce = +(alvo.delta_ce + (emCE(dono) ? c1 : 0) - (emCE(donoAnt) ? c0 : 0)).toFixed(2);
        alvo.comissao = {ant: c0, atual: c1, delta: dCom};
        if (alvo.ev_fim != null) alvo.ev_fim += dCom;
        else { alvo.patr_ant = p0 + c0; alvo.patr_atual = p1 + c1; }
        // só a comissão mudou: não é "sem efeito", alguém tem de dizer a causa
        if (['sem_efeito', 'renome'].includes(alvo.sugestao)) alvo.sugestao = null;
      }
    }
  }
  /* Ocorrência de local que o registro do mês traz e a planilha não mostra: o LEGADO
     DA PAO GRANDE foi para o arrendamento em 05/09/2026, mas a cópia de agosto
     (AGO_26_v3, editada já em setembro) trazia o local novo. De agosto para setembro
     nada mudava e a saída sumia do mês em que aconteceu. Vira movimentação sem
     efeito no patrimônio, com a ocorrência como origem. */
  /* O mesmo vale para ocorrência de VENDA, COMPRA, CANCELAMENTO, DOAÇÃO ou ÓBITO que a
     planilha não reflete (24/11/2026): o LATINO DA PAO GRANDE tem duas linhas, e em
     out/26 o haras lançou "VENDA CANCELADA" nas duas mas só mexeu na cota da (CARLA)
     — a (EDUARDO) ficou em 22,5% e a ocorrência dela não aparecia em lugar nenhum da
     fila. Entra sem sugestão e com aviso: ou a planilha está certa e é sem efeito,
     ou o haras esqueceu a cota. */
  const fala = x => x.tipo === 'financeira'
    && ((cancelamento(x.ocorrencia) || {}).tipo || classePelaPalavra(x.ocorrencia) || /COMPR/.test(norm(x.ocorrencia)));
  /* TODA ocorrência do mês na lista do haras entra na fila (Arthur, 09/12/2026:
     "precisa estar tudo"). Antes só entravam as de local e as que falam em
     compra/venda/cancelamento, e ainda saíam as de animal com cota 0 e as sem
     linha na planilha. Em nov/26 nove ocorrências ficavam fora da fila — a troca
     de VENDIDO PENDENTE DE SAÍDA para VENDIDO E ENTREGUE (LEVADA, PARADIGMA NADIA,
     OLGA, OMEGA, PARIS) e as duas dos embriões confirmados com 60 dias — e só
     apareciam na Conciliação como "log sem efeito". A conta agora é por
     ocorrência: a que não está no log de nenhuma movimentação vira uma, sem
     efeito no patrimônio. */
  /* UMA OCORRÊNCIA, UM ITEM (Arthur, 09/12/2026: a fila de nov/26 tinha 33 itens
     para uma lista de 36 linhas). A movimentação única do animal levava no log
     todas as ocorrências dele no mês, e a que não mexe no patrimônio sumia
     dentro dela: o PERFUME DA PAO GRANDE (CARLA) tem a venda de 13/11 (cota 50%
     -> 0) e a entrega de 18/11 (VENDIDO E ENTREGUE, local OUTROS), e só a venda
     aparecia como item. Agora a movimentação fica com as ocorrências que
     explicam o Δ dela e cada uma das outras vira um item próprio, sem efeito.
     Movimentação sem Δ (troca de status, local, nascimento) fica com a primeira
     ocorrência e as outras também saem. Evento da corrente (`k#1`...),
     receptoras e resto já são uma ocorrência cada e não entram aqui. */
  const STATUS_VENDIDO = /\bVENDID[OA]\s+(?:E\s+ENTREGUE|PENDENTE(?:\s+DE)?\s+SAIDA)\b/g;
  const mexe = x => /PORCENTAGEM|\bCOTA\b|\bVALOR\b|R\s*\$|ENTR(?:OU|ARAM)\s+NO\s+PLANTEL|INSERID|VEND|COMPR|DOA[CD]|DOOU|OBITO|MORT|MORREU|CANCEL|DEVOL|REPOSI|BAIXA/
    .test(norm(x.ocorrencia).replace(STATUS_VENDIDO, ''));
  const porData = (x, y) => new Date(x.data) - new Date(y.data) || x.ord - y.ord;
  const soltas = [];   // [chave da linha, ocorrência] que vão virar item próprio
  for (const m of movs) {
    if (m.chave !== m.chave_linha || (m.log || []).length < 2) continue;
    const L = m.log.slice().sort(porData);
    let fica = Math.abs(m.delta) >= 0.01 ? L.filter(mexe) : [L[0]];
    if (!fica.length) fica = L;   // nenhuma explica o Δ: não há o que separar
    /* Embrião vendido ANTES de entrar no plantel (Arthur, 09/12/2026): é uma
       entrada só, da cota que ficou. O JAVA DA PAO GRANDE X XODO PORTEIRA AZUL
       29/08/2026 RECEP 517 (nov/26) teve 50% vendidos no V Leilão e depois "ENTROU
       NO PLANTEL CONFIRMADO COM 60 DIAS" a R$ 150.000: o mês é a entrada de 50%,
       +R$ 75.000 de embrião — não entrada de 100% e venda de 50%. As duas
       ocorrências ficam no mesmo item, que é o que mexe no patrimônio, e por isso
       acima elas não se separam (as duas "mexem"). */
    m.log = fica;
    for (const x of L) if (!fica.includes(x)) soltas.push([m.chave_linha, x]);
  }

  /* TODA ocorrência do mês na lista do haras entra na fila (Arthur, 09/12/2026:
     "precisa estar tudo"). Antes só entravam as de local e as que falam em
     compra/venda/cancelamento, e ainda saíam as de animal com cota 0 e as sem
     linha na planilha. Em nov/26 nove ocorrências ficavam fora da fila — a troca
     de VENDIDO PENDENTE DE SAÍDA para VENDIDO E ENTREGUE (LEVADA, PARADIGMA NADIA,
     OLGA, OMEGA, PARIS) e as duas dos embriões confirmados com 60 dias — e só
     apareciam na Conciliação como "log sem efeito". */
  const cobertas = new Set(soltas.map(([, x]) => x.ord));
  for (const m of movs) for (const x of (m.log || [])) if (Number.isFinite(x.ord)) cobertas.add(x.ord);
  const comMov = new Set(movs.map(m => m.chave_linha));
  /* De quem é a ocorrência solta. O achaNome aceitava prefixo de 25 letras com
     um dos lados curto, e aí "LOTERIA DA PAO GRANDE X ENCANTADO DO AGROTEXAS
     01/11/2025 RECEP 442" (o embrião que nasceu e virou QUINTUS em out/26) caía
     na égua LOTERIA DA PAO GRANDE. Aqui vale: nome igual (deste mês ou do
     anterior); igual sem DO/DA/DE e sem espaço — o log escreve "ORFEU DO MH2 DA
     PAO GRANDE" e a planilha "ORFEU MH2 DA PAO GRANDE"; ou prefixo de 25 com os
     DOIS nomes longos, que é o nome truncado. Fora disso a ocorrência fica com o
     nome do log, sem linha — na fila do mesmo jeito. */
  const solto = s => s.replace(/\b(?:D[AEO]S?|E)\b/g, '').replace(/[^A-Z0-9]/g, '');
  const idxLog = {}, idxSolto = {};
  const poe = (nome, k) => {
    if (!(nome in idxLog)) idxLog[nome] = k;
    const s = solto(nome);
    idxSolto[s] = s in idxSolto && idxSolto[s] !== k ? null : k;
  };
  for (const par of efet) poe(norm(par.l[par.ix.nome]), chaveCom(par.l, par.ix));
  for (const par of efetAnt) { const k = chaveCom(par.l, par.ix); poe(norm(par.l[par.ix.nome]), ponte[k] || k); }
  const chaveDoLog = nome => {
    if (idxLog[nome]) return idxLog[nome];
    if (idxSolto[solto(nome)]) return idxSolto[solto(nome)];
    if (nome.length >= 25) {
      const c = [...new Set(Object.entries(idxLog).filter(([n]) => n.length >= 25
        && (n.startsWith(nome.slice(0, 25)) || nome.startsWith(n.slice(0, 25)))).map(([, k]) => k))];
      if (c.length === 1) return c[0];
    }
    return `LOG:${nome}`;
  };
  for (const x of log) {
    if (cobertas.has(x.ord)) continue;
    const k = chaveDoLog(norm(x.produto));
    /* Animal com UMA movimentação de Δ e a ocorrência mexe no patrimônio: é
       dela. O ORFEU MH2 DA PAO GRANDE de out/26 desceu de 48,8% para 23,8% em
       duas vendas lançadas como "ORFEU DO MH2": a venda de −R$ 29.940 ficava
       só com as trocas de local e as duas vendas num item à parte. */
    const doAnimal = movs.filter(m => m.chave_linha === k);
    if (mexe(x) && doAnimal.length === 1 && Math.abs(doAnimal[0].delta) >= 0.01) {
      doAnimal[0].log = [...(doAnimal[0].log || []), x].sort(porData);
      continue;
    }
    soltas.push([k, x]);
  }
  soltas.sort((a, b) => porData(a[1], b[1]));
  const nSoltas = {};
  for (const [k, x] of soltas) {
    nSoltas[k] = (nSoltas[k] || 0) + 1;
    const itens = [x];
    const pb = B[k], l = pb ? pb.l : null, ixl = pb ? pb.ix : ix;
    const q = l ? num(l[ixl.cota]) : 0, v = l ? num(l[ixl.valor]) : 0;
    const dono = l ? donoDaLinha(l, ixl) : null;
    /* Ocorrência que só mexe na COLUNA DE SÓCIOS não muda a nossa cota: a do LATINO
       (EDUARDO) em out/26 tira os quatro compradores da coluna, e a cota cancelada
       voltou toda para a linha (CARLA). Entra na fila como sem efeito, sem alarme. */
    const soSocios = itens.filter(fala).every(x => /COLUNA\s+D[EO]S?\s+SOCIO/.test(norm(x.ocorrencia)));
    /* o alarme "fala em movimentação e a planilha não mudou" só vale para animal
       nosso (cota > 0) que não teve movimentação nenhuma no mês: com cota 0 a
       ocorrência é de quem já saiu (a entrega do vendido), e com movimentação a
       variação já está nela */
    const semEfeito = itens.some(fala) && !soSocios && !!(l && q) && !comMov.has(k);
    /* "ENTROU NO PLANTEL" sem Δ: a ficha tem de dizer POR QUE não é entrada. Em
       nov/26 o haras relançou em 30/11 os embriões que já tinham entrado em
       out/26 — JAVA X XODO RECEP 7 (16/10, R$ 180.000), LOTERIA X LATINO RECEP 526
       e NINA X LATINO RECEP 77 (23/10) já estavam com valor na planilha de
       outubro — e o JUSTICA X IMPERIO SAPECADO RECEP 476 entrou com cota 0, já
       vendido. Contar de novo seria entrada em dobro. */
    const entrada = /ADICIONAD\w*\s+NO\s+PLANTEL|ENTR(?:OU|ARAM)\s+NO\s+PLANTEL|INSERID/;
    let jaEntrou = null;
    if (entrada.test(norm(x.ocorrencia)) && A[k]) {
      const ini = new Date(+mes.slice(0, 4), +mes.slice(5, 7) - 1, 1);
      jaEntrou = (histPorNome[chaveLog(x.produto)] || [])
        .filter(h => h.data < ini && entrada.test(norm(h.ocorrencia)))
        .sort((p, r) => r.data - p.data)[0] || null;
    }
    // fala em cota/valor/venda e o animal teve movimentação: sem palpite, alguém olha
    const classifica = mexe(x) && comMov.has(k) && !soSocios;
    movs.push({
      // a primeira ocorrência solta do animal mantém a chave de antes (`k#log`)
      chave: nSoltas[k] === 1 ? `${k}#log` : `${k}#log${nSoltas[k]}`, chave_linha: k, linha: l,
      nome: l ? l[ixl.nome] : x.produto, sufixo: l ? l[ixl.sufixo] : '',
      categoria: l ? l[ixl.categoria] : '', status: l ? l[ixl.status] : '', dono,
      cota_ant: q, cota_atual: q, valor_ant: v, valor_atual: v, patr_ant: q * v, patr_atual: q * v,
      entrou: false, saiu: false, renome: null, dono_ant: dono, mudou_dono: null,
      mudou_status: null, mudou_local: null, mudou_categoria: null, posterior: null,
      no_escopo: true, so_log: true, com_mov: comMov.has(k) || null,
      local_atual: l && x.tipo === 'local' ? l[ixl.local] : '',
      ja_entrou: jaEntrou ? {data: jaEntrou.data, ocorrencia: jaEntrou.ocorrencia} : null,
      entrou_vendido: (entrada.test(norm(x.ocorrencia)) && !!l && !q && !A[k]) || null,
      log_sem_efeito: semEfeito || null, so_socios: (itens.some(fala) && soSocios) || null,
      delta: 0, delta_carla: 0, delta_ce: 0, sugestao: semEfeito || classifica ? null : 'sem_efeito',
      log: itens, evento: null,
    });
  }
  /* Mesma ordem do arquivo importado (Arthur, 23/11/2026): primeiro pela posição
     da ocorrência na aba MOVIMENTAÇÕES; o que não tem ocorrência no mês vem
     depois, na ordem das linhas da aba PLANTEL. Eventos do mesmo animal seguem
     cada um a sua ocorrência. Era maior |Δ| primeiro, que embaralhava a lista
     em relação à planilha que o haras manda. */
  const linhaNoArquivo = {};
  d.linhas.forEach((l, i) => { const k = chaveCom(l, ix); if (!(k in linhaNoArquivo)) linhaNoArquivo[k] = i; });
  const posLog = m => Math.min(Infinity, ...(m.log || []).map(x => x.ord).filter(Number.isFinite));
  const posLinha = m => (m.chave_linha in linhaNoArquivo) ? linhaNoArquivo[m.chave_linha] : Infinity;
  const cmp = (a, b) => a === b ? 0 : a < b ? -1 : 1;
  movs.sort((x, y) => cmp(posLog(x), posLog(y)) || cmp(posLinha(x), posLinha(y)));
  /* Animal fora do plantel que o haras não zerou (ver foraSemZerar): a ficha
     avisa. Se a cota ficou, o saldo segura o animal que saiu e qualquer palpite
     (o típico é 'sem_efeito': o status mudou e a cota não) esconderia isso — sai
     sem sugestão, para alguém olhar e pedir a correção ao haras. */
  const semZerar = foraSemZerar(mes);
  for (const m of movs) {
    const x = semZerar.get(m.chave_linha);
    if (!x) continue;
    m.sem_zerar = x;
    if (num(m.cota_atual)) m.sugestao = null;
  }
  return {movs, log, renomes};
}

/* Cancelamento DESFAZ um evento anterior, e a mesma palavra serve pros dois
   sentidos: "VENDA CANCELADA" devolve cota pra Pao Grande, "COMPRA CANCELADA"
   zera a cota de animal que nunca foi nosso. Sem ler isso, o aumento de cota de
   uma venda cancelada era sugerido como 'compra' — evento que não houve.
   As regras são as mesmas de scripts/_pg_cancelamentos.py (58 ocorrências reais
   do controle de plantel); mexer em uma, mexer na outra. */
const RX_CANCEL_TERCEIRO = /CANCEL\w*\s+A\s+COMPRA|COMPRA\s+DE\s+[\d,.]+%?\s+CANCEL/;
const RX_CANCEL_COMPRA = /COMPRA\s+CANCELAD/;
const RX_CANCEL_VENDA = /VENDA[^.]{0,80}?CANCELAD|CANCELAD\w*\s+A\s+VENDA|CANCELAMENTO\s+DE/;
const RX_CANCEL_REVENDA = /CANCELAD\w*[^.]{0,40}?VENDID/;

/* Cancelamento de venda: o que ele é depende de QUANDO a venda foi.

   Regra do Arthur (17/09/2026): venda cancelada no MESMO ano é estorno da
   venda — as duas pernas se anulam dentro do exercício. Em ano DIFERENTE é
   recompra: o exercício anterior já fechou com a cota reduzida, então a cota
   voltando agora é entrada nova neste ano.

   Dá pra decidir porque o log do haras é CUMULATIVO — carrega a vida inteira do
   animal, não só o mês. NIOBIO DA PAO GRANDE, no arquivo de fevereiro:
     2025-10-17  VENDIDO 25% PARA VITOR BEZERRA ... COTA DE 75 PARA 25%
     2026-02-11  VENDA DE 25% PARA VITOR BEZERRA CANCELADA - DE 50 PARA 75%
   Anos diferentes, logo compra. Era uma das compras de fev/26 que o resumo
   original tinha e o nosso não via. */
const RX_VENDA_LOG = /VEND[AI]/;

function anoDaVendaOriginal(historico, quando){
  if (!historico || !historico.length || !quando) return null;
  const t = quando instanceof Date ? quando.getTime() : new Date(quando).getTime();
  let achado = null;
  for (const x of historico) {
    const d = x.data instanceof Date ? x.data : new Date(x.data);
    if (!(d.getTime() < t)) continue;                       // só o que veio antes
    const s = norm(x.ocorrencia);
    if (!RX_VENDA_LOG.test(s) || /CANCEL/.test(s)) continue;  // venda, e não outro cancelamento
    if (!achado || d > achado) achado = d;                  // a mais recente antes do cancelamento
  }
  return achado ? achado.getFullYear() : null;
}

function cancelamento(oc){
  const s = norm(oc);
  if (!/CANCEL/.test(s)) return null;
  if (RX_CANCEL_REVENDA.test(s)) return {tipo: 'venda', sentido: 'sai', revenda: true};
  if (RX_CANCEL_TERCEIRO.test(s)) return {tipo: 'venda', sentido: 'volta'};
  if (RX_CANCEL_COMPRA.test(s)) return {tipo: 'compra', sentido: 'sai'};
  if (RX_CANCEL_VENDA.test(s)) return {tipo: 'venda', sentido: 'volta'};
  return {tipo: null, sentido: null};
}

/* A venda que o cancelamento desfaz é a DAQUELA CONTRAPARTE, não simplesmente a
   última. O animal pode ter vendas empilhadas de anos diferentes, e aí a regra
   do ano decide errado se pegar a venda mais recente:

     OLGA DA PAO GRANDE (CARLA)
       2025-02-27  VENDIDO 25% NO LEILAO - PASSOU DE 50% PARA 25%
       2026-03-13  VENDIDO 25% PARA DEIWSON LEITE NO XVI LEILAO PAO GRANDE
       2026-05-08  CANCELAMENTO DE 25% DE JULIANO MARQUES - VOLTOU A COTA...
     PEDRITA DA PAO GRANDE (CARLA)
       2026-03-13  VENDIDO 50% PARA GILLES RODRIGUES NO XVI LEILAO PAO GRANDE
       2026-07-..  VENDA PARA GILLES RODRIGUES CANCELADA - MUDOU A COTA...

   As duas são cancelamentos de 2026 com venda de 2026 na frente, mas o mapa
   lança a OLGA em compras (R$ 20.000) e a PEDRITA em nada — porque a venda que
   a OLGA desfaz é a de 2025 (o JULIANO nunca aparece como comprador no log,
   sinal de venda antiga, de quando o haras não anotava o nome) e a da PEDRITA é
   a de março do mesmo ano, que se estorna contra ela. */
const RX_CONTRAPARTE = [
  /(?:VENDA|VENDID[AO]|COMPRA)\s*(?:DE\s*[\d,.]+\s*%\s*)?PARA\s+([A-Z][A-Z\s]{2,40}?)\s+CANCELAD/,
  /CANCELAMENTO\s+(?:DE\s*[\d,.]+\s*%\s*)?DE\s+([A-Z][A-Z\s]{2,40}?)(?:\s+-|$)/,
  /CANCELAD\w*\s+([A-Z][A-Z\s]{2,40}?)(?:\s+-|$)/,
];
function contraparteCancelamento(oc){
  for (const rx of RX_CONTRAPARTE) { const m = rx.exec(oc); if (m) return m[1].trim(); }
  return null;
}

/* "VENDAS CANCELADAS PARA CAIO HENRIQUE, JOAO GUILHERME, MATHEUS LICURGO E RUI
   EFERSON." — LATINO DA PAO GRANDE (CARLA), out/26. Nenhuma das regras de
   RX_CONTRAPARTE lia "CANCELADAS PARA <lista>": sem nome, valia a última venda do
   log (HEITOR JACINTO, mar/26, mesmo ano) e o cancelamento saía como estorno de
   venda. As vendas canceladas não estão no log — são antigas —, então é compra. */
const RX_CANCEL_PARA_LISTA = /CANCELAD\w*\s+PARA\s+([A-Z][A-Z\s,]+?)(?:\.|\s+-|$)/;
function contrapartesCancelamento(oc){
  const m = RX_CANCEL_PARA_LISTA.exec(oc);
  if (m) return m[1].split(/\s*,\s*|\s+E\s+/).map(s => s.trim()).filter(s => s.length >= 3);
  const um = contraparteCancelamento(oc);
  return um ? [um] : [];
}

function anoDaVendaCancelada(historico, oc, quando){
  const nomes = contrapartesCancelamento(norm(oc || ''));
  if (!nomes.length) return anoDaVendaOriginal(historico, quando);
  /* Cada contraparte nomeada procura a venda DELA (nome inteiro, depois só o
     primeiro nome — o log abrevia). Vale a mais recente que achar; nenhuma
     achada quer dizer venda antiga. */
  let ano = null;
  for (const nome of nomes) {
    for (const alvo of [nome, nome.split(/\s+/)[0]]) {
      const rx = new RegExp(`\\b${alvo.replace(/[^A-Z\s]/g, '')}\\b`);
      let achado = null;
      for (const x of (historico || [])) {
        const s = norm(x.ocorrencia);
        if (!RX_VENDA_LOG.test(s) || /CANCEL/.test(s) || !rx.test(s)) continue;
        const d = x.data instanceof Date ? x.data : new Date(x.data);
        if (!achado || d > achado) achado = d;
      }
      if (achado) { ano = Math.max(ano || 0, achado.getFullYear()); break; }
    }
  }
  return ano;   // null: contraparte nomeada e sem venda dela no log — a venda é antiga
}

/* Cancelamento que devolve cota: estorno se a venda foi no mesmo exercício,
   recompra se foi em outro. Sem saber o ano da venda, vale recompra — é o caso
   da venda antiga, anterior ao log nomear comprador.
   Vale também para BAIXA TOTAL de ano anterior (animal que tinha saído inteiro e
   volta pelo cancelamento): é recompra, não reavaliação (Arthur, 23/11/2026). */
function classeDoCancelamento(itensLog, historico){
  const item = (itensLog || []).find(x => /CANCEL/.test(norm(x.ocorrencia)));
  if (!item) return null;
  const quando = item.data instanceof Date ? item.data : new Date(item.data);
  const anoCanc = quando && !isNaN(quando) ? quando.getFullYear() : null;
  const anoVenda = anoDaVendaCancelada(historico, item.ocorrencia, quando);
  return (anoCanc && anoVenda === anoCanc) ? 'venda' : 'compra';
}

/* ---------- a classe que a PALAVRA do log dá ----------

   Serve tanto para a movimentação inteira quanto para um evento solto, e a
   ordem é a ordem em que a Controladoria decide. Cada linha foi medida contra o
   Resumo Contábil de jan a jul/2026:

   1. REPOSIÇÃO PARA <alguém> é doação, não venda. A POTRA MORENA L2 X DAMASCO
      (fev, R$ 75.000, "REPOSICAO PARA RENATO ALCATRUZ, MAURICIO PIERROT E
      BERNARDO BORIO") está com status VENDIDO no arquivo do haras e mesmo assim
      o mapa lança em baixa por morte/doação; o mesmo vale para a LOTERIA X
      FAVACHO ALCATEIA de março (R$ 18.250, "REPOSICAO DE EMBRIAO PARA NELSON
      JOANES GOMES"). Nada saiu vendido: repôs-se um animal a quem tinha direito.
   2. Embrião que sai na DIVISÃO DOS EMBRIÕES da estação, ou como embrião de
      reposição, volta contra a própria linha de embriões — não vira venda. Em
      jul/26 a BEGONIA Q-MARCHA X OLIMPO (R$ 30.000) foi para o Bruno Guedes
      nessa divisão e o resumo publica embriões de R$ 82.500, exatamente os
      R$ 112.500 que entraram menos ela.
   3. Ceder pedaço de cota a sócio ("INCLUSAO DE 1,25% PARA O SOCIO") é doação:
      o PLATAO DA PAO GRANDE aparece no mapa com −R$ 625 em morte/doação, não em
      venda. Não confundir com "INCLUSAO DO SOCIO", que é rearranjo de sociedade
      e o mapa lança como venda (PRINCESA MANNA, −R$ 3.840).
   4. Venda ganha do óbito quando as duas coisas acontecem no mesmo mês. O
      JUSTICA DA PAO GRANDE X OLIMPO DO MH (vendido 50% em 13/03, abortou em
      31/03) está no mapa como baixa por VENDA de R$ 36.000. */
const RX_REPOSICAO_PARA = /REPOSICAO\s+(?:DE\s+[A-Z]+\s+)?PARA\s+[A-Z]/;
const RX_EMBRIAO_SAI = /DIVISAO\s+DOS\s+EMBRIOES|EMBRIAO\s+DE\s+REPOSICAO/;
const RX_COTA_AO_SOCIO = /INCLUSAO\s+DE\s+[\d,.]+\s*%\s*PARA\s+O\s+SOCIO/;

function classePelaPalavra(oc){
  const o = norm(oc);
  if (RX_REPOSICAO_PARA.test(o)) return 'doacao';
  if (RX_EMBRIAO_SAI.test(o)) return 'embriao';
  if (RX_COTA_AO_SOCIO.test(o)) return 'doacao';
  if (/VENDID|VENDA|VENDEU/.test(o)) return 'venda';
  if (/MORREU|MORTE|OBITO|ABORTOU/.test(o)) return 'morte';
  if (/DOAD|DOACAO|DEVOLU/.test(o)) return 'doacao';
  return null;
}

/* ---------- decomposição do mês em EVENTOS ----------

   O motor fazia UMA movimentação por animal por mês, com o delta líquido, e
   classificava esse líquido uma vez só. A Controladoria lança evento por
   evento, e é por isso que o PLATAO DA PAO GRANDE de abril não fechava:

     log: COMPRADO 25% DE ALEXANDRE DE MORAIS POR R$40K - COTA 46,25 -> 71,25%
          VENDIDO 5% PARA ANTONIO AZEVEDO - COTA 71,25 -> 66,25%
     mapa : compra 40.000 · venda -2.500 · reavaliação -27.500
     motor: compra 10.000            <- só o líquido dos dois

   Duas regras saem daí, e as duas estão escritas no próprio log:

   1. cada ocorrência que move a cota é um evento, com o valor da sua fatia
      (Δcota × valor unitário);
   2. compra com PREÇO declarado entra pelo preço, e a diferença entre o preço
      e o valor da fatia vira reavaliação — 40.000 pagos por 12.500 de cota são
      compra 40.000 e reavaliação −27.500, que somam os mesmos +12.500 do
      patrimônio. A decomposição nunca muda o total do mês; só reparte.

   Quando o log não explica a variação inteira, nada disso se aplica: a
   movimentação continua inteira, como antes. Explicar pela metade seria pior
   que não explicar. */

const RX_COTA_DE_PARA = /(?:MUDOU\s+)?(?:A\s+)?(?:%|COTA|PORCENTAGEM)\s*(?:DE|ERA)\s*([\d,.]+)\s*%?\s*(?:PARA|P\/|PASSOU\s+PARA|->)\s*([\d,.]+)\s*%/;
const RX_PRECO = /POR\s*R?\$?\s*([\d.,]+)\s*(K|MIL)?\b/;
const RX_PCT_EVENTO = /\b(VENDID[AO]|VENDA|COMPRAD[AO]|COMPRA|DOAD[AO]|DOACAO)\b[^.]{0,40}?([\d,.]+)\s*%/;

const _num = t => Number(String(t).replace(/\./g, '').replace(',', '.'));

/* Preço declarado na ocorrência: "POR R$40K", "POR R$ 40.000", "POR 40 MIL". */
function precoDeclarado(oc){
  const m = RX_PRECO.exec(oc);
  if (!m) return null;
  const v = _num(m[1]);
  if (!isFinite(v) || !v) return null;
  return m[2] ? v * 1000 : v;
}

/* Transição de cota da ocorrência, em fração (0,4625 -> 0,7125). */
function cotaDaOcorrencia(oc){
  const m = RX_COTA_DE_PARA.exec(oc);
  if (!m) return null;
  const de = _num(m[1]) / 100, para = _num(m[2]) / 100;
  if (!isFinite(de) || !isFinite(para)) return null;
  return {de, para};
}

/* Quebra o mês de UM animal em eventos. Devolve null quando o log não explica a
   variação de cota inteira — aí o chamador mantém a movimentação única. */
function eventosDoMes(itensLog, q0, q1, valor){
  if (!itensLog || !itensLog.length) return null;
  const passos = [];
  for (const it of itensLog) {
    const oc = norm(it.ocorrencia);
    const c = cotaDaOcorrencia(oc);
    if (!c) continue;
    passos.push({oc, de: c.de, para: c.para, preco: precoDeclarado(oc), data: it.data,
                 texto: it.ocorrencia, ord: it.ord});
  }
  if (!passos.length) return null;
  // a corrente tem de começar na cota do mês anterior e terminar na do mês
  const tol = 0.0005;
  if (Math.abs(passos[0].de - q0) > tol) return null;
  if (Math.abs(passos[passos.length - 1].para - q1) > tol) return null;
  for (let i = 1; i < passos.length; i++) {
    if (Math.abs(passos[i].de - passos[i - 1].para) > tol) return null;   // corrente quebrada
  }
  return passos.map(p => {
    const dCota = p.para - p.de;
    return {...p, dCota, valorFatia: dCota * valor};
  });
}

/* Classe de um evento de cota: cancelamento primeiro, depois a PALAVRA, e só
   então o sinal.

   O cancelamento tem de vir antes porque a cota voltando parece compra em
   qualquer leitura de sinal, e nem sempre é: a PEDRITA de julho é estorno da
   venda de março (mesmo ano) e o mapa não lança compra nenhuma no mês.

   A palavra vem antes do sinal porque doação tem as duas direções: a mesma
   PEDRITA RECEBEU 25% de doação (+R$ 7.500) e o mapa lança isso em "Baixas por
   Morte/Doação" com sinal positivo.

   `estrito` (corrente em ordem, desde nov/26): "VENDIDO" com a cota SUBINDO não
   é venda nossa. A LOUCURA DA PAO GRANDE X FIGO DO YURI (EDUARDO) foi de 50% a
   100% "POIS FOI VENDIDO ANTES DE NASCER (COMBINADO)" — a metade da Carla
   passando para o Eduardo — e a palavra sugeria venda de +R$ 37.500. Sem
   sugestão, quem classifica decide. */
function classeDoEvento(e, hist, estrito){
  const oc = norm(e.oc);
  const compra = e.dCota > 0;
  const canc = cancelamento(oc);
  /* compra nossa cancelada é estorno da compra (negativa), como no sugere();
     sem esta linha o sinal a fazia virar venda */
  const peloCanc = (canc && canc.sentido === 'volta'
                     && classeDoCancelamento([{data: e.data, ocorrencia: e.oc}], hist))
    || (canc && canc.tipo === 'compra' && canc.sentido === 'sai' ? 'compra' : null);
  if (peloCanc) return peloCanc;
  const pal = classePelaPalavra(oc);
  if (estrito && pal === 'venda' && compra) return null;
  return pal || (compra ? 'compra' : 'venda');
}

/* ---------- eventos do mês na ORDEM do log (desde nov/26) ----------

   Os eventos do mês são SEMPRE separados, e cada um vale pelo valor que o
   animal tinha quando aconteceu (Arthur, 09/12/2026).

   A JAVA DA PAO GRANDE de nov/26 teve venda de 50% em 16/11, valendo
   R$ 2.000.000, e reavaliação para R$ 3.600.000 em 30/11. São venda −1.000.000
   e reavaliação +800.000 nos 50% que ficaram. O eventosDoMes acima não lia
   "PARA 50% - ESTAVA 100%" e a linha virava −200.000 de venda (o líquido); e,
   lendo, valeria a venda pelo valor do FIM do mês — reavaliação antes da venda
   (+1.600.000 e −1.800.000).

   A LOUCURA DA PAO GRANDE X FIGO DO YURI (EDUARDO) foi de 50% a 100% e voltou
   a 50% na venda do leilão, no mesmo dia. Pelo líquido não mudou nada, e a fila
   acusava "o haras esqueceu a cota".

   A corrente parte da linha do mês anterior (cota e valor da planilha) e anda
   pelo log em ordem de data e de posição na aba: mudança de cota vale
   Δcota × valor do momento; mudança de valor vale cota do momento × Δvalor. O
   "ESTAVA" do texto não entra — a régua é a planilha. Se a corrente não chega
   à cota da planilha do mês, o log não explica o mês e devolve null (fica o
   caminho de antes, com o aviso de cota que o haras não mexeu). Valor que muda
   sem ocorrência vira resíduo de reavaliação.

   Antes de nov/26 nada disto roda: mês fechado não muda de número. */
const EVENTOS_DESDE = '2026-11';
/* Comissão na movimentação (ver `dCom` em movimentacaoDoMes): só daqui em diante,
   para os meses fechados não mudarem de número. */
const COMISSAO_DESDE = '2026-11';
const RX_PCT_PARA = /(?:PORCENTAGEM|COTA|\bA\s+%)\s+PARA\s+([\d.,]+)\s*%/g;
const RX_COTA_DE_PARA_G = new RegExp(RX_COTA_DE_PARA.source, 'g');
const RX_VALOR_PARA = /VALOR\s+(?:DE\s+R\s*\$\s*[\d.,]+\s+)?PARA\s+R\s*\$\s*([\d.,]+)/g;

function eventosEmOrdem(itensLog, q0, v0, q1){
  if (!itensLog || !itensLog.length) return null;
  const quando = x => {
    const d = x.data instanceof Date ? x.data : new Date(x.data);
    return isNaN(d) ? 0 : d.getTime();
  };
  const its = [...itensLog].sort((x, y) => (quando(x) - quando(y)) || ((x.ord ?? 0) - (y.ord ?? 0)));
  let q = q0, v = v0;
  const evs = [];
  for (const it of its) {
    const oc = norm(it.ocorrencia);
    // uma ocorrência pode trazer cota e valor: valem na ordem em que aparecem no texto
    const achados = [
      ...[...oc.matchAll(RX_PCT_PARA)].map(m => ({pos: m.index, tipo: 'cota', para: _num(m[1]) / 100})),
      ...[...oc.matchAll(RX_COTA_DE_PARA_G)].map(m => ({pos: m.index, tipo: 'cota', para: _num(m[2]) / 100})),
      ...[...oc.matchAll(RX_VALOR_PARA)].map(m => ({pos: m.index, tipo: 'valor', para: _num(m[1])})),
    ].filter(x => isFinite(x.para)).sort((x, y) => x.pos - y.pos);
    for (const x of achados) {
      const antes = q * v, dCota = x.tipo === 'cota' ? x.para - q : 0;
      if (x.tipo === 'cota') q = x.para; else v = x.para;
      const depois = q * v;
      // o mesmo % lido por duas regras, ou cota mudando com valor zero: não move nada
      if (Math.abs(depois - antes) < 0.01) continue;
      evs.push({tipo: x.tipo, oc, data: it.data, texto: it.ocorrencia, ord: it.ord, dCota,
                valorFatia: depois - antes, ev_ant: antes, ev_fim: depois,
                preco: x.tipo === 'cota' ? precoDeclarado(oc) : null});
    }
  }
  if (!evs.length || Math.abs(q - q1) > 0.0005) return null;
  return {evs, q, v};
}

/* Os movimentos da corrente: um por evento (compra com preço declarado abre a
   reavaliação da diferença, como no eventosDoMes), mais o resíduo do valor que
   mudou sem ocorrência. A soma é sempre o delta da linha. */
function movsDaCorrente(cad, k, hist, p0, p1, itensLog){
  const out = [];
  let somado = 0;
  cad.evs.forEach((e, i) => {
    const umLog = [{data: e.data, ocorrencia: e.texto, ord: e.ord}];
    const ch = `${k}#${i + 1}`;
    if (e.tipo === 'valor') {
      out.push({chave: ch, delta: e.valorFatia, classe: 'reavaliacao', log: umLog,
                rotulo: 'mudança de valor no log', extra: {ev_ant: e.ev_ant, ev_fim: e.ev_fim}});
    } else {
      const cls = classeDoEvento(e, hist, true);
      if (cls === 'compra' && e.preco && e.dCota > 0) {
        out.push({chave: ch, delta: e.preco, classe: 'compra', log: umLog, rotulo: 'compra pelo preço pago',
                  extra: {ev_ant: e.ev_ant, ev_fim: e.ev_ant + e.preco}});
        const ajuste = e.valorFatia - e.preco;
        if (Math.abs(ajuste) >= 1) out.push({chave: ch + 'r', delta: ajuste, classe: 'reavaliacao', log: umLog,
          rotulo: 'diferença entre o preço pago e o valor de cota',
          extra: {ev_ant: e.ev_ant + e.preco, ev_fim: e.ev_fim}});
      } else {
        out.push({chave: ch, delta: e.valorFatia, classe: cls, log: umLog, rotulo: null,
                  extra: {ev_ant: e.ev_ant, ev_fim: e.ev_fim}});
      }
    }
    somado += e.valorFatia;
  });
  const resto = (p1 - p0) - somado;
  if (Math.abs(resto) >= 1) out.push({chave: `${k}#resto`, delta: resto, classe: 'reavaliacao', log: itensLog,
    rotulo: 'variação de valor que o log não explica', extra: {ev_ant: p0 + somado, ev_fim: p1}});
  return out;
}

/* ---------- as duas pernas do mês das receptoras ----------

   A linha das receptoras é agregada: uma só linha carrega o rebanho inteiro, e
   o que se move é o VALOR do conjunto. Um mês com compra E saída chegava aqui
   como um número líquido só, e ia inteiro para uma classe — em abr/26 os
   R$ 77.105 líquidos escondiam a venda de 38 receptoras (−R$ 78.905) e a compra
   de uma do Jacques Ribeiro (+R$ 1.800), que é como o mapa lança.

   A compra entra pelo PREÇO DECLARADO no log ("POR R$1800,00", "POR R$3K",
   "POR R$2.000,00 CADA" com a quantidade), e o que sobra do líquido é a outra
   perna — venda, morte ou devolução, conforme a palavra. Com mais de uma perna
   de saída não dá para repartir sem inventar rateio, e aí a linha volta a ser
   uma movimentação só, que a conciliação resolve na mão. */
const RX_QTD_RECEP = /COMPRA(?:MOS|DAS|DOS)?\s+(?:DE\s+)?(\d+)\s*RECEP/;

function pernasDasReceptoras(itensLog, liquido){
  if (!itensLog || !itensLog.length) return null;
  const compras = [], saidas = [];
  for (const it of itensLog) {
    const oc = norm(it.ocorrencia);
    const m = RX_QTD_RECEP.exec(oc);
    const preco = m ? precoDeclarado(oc) : null;
    if (m && preco) {
      const qtd = /\bCADA\b/.test(oc) ? Number(m[1]) || 1 : 1;
      compras.push({item: it, valor: preco * qtd, classe: 'compra',
                    rotulo: 'compra de receptoras pelo preço declarado'});
    } else if (classePelaPalavra(oc)) {
      saidas.push({item: it, classe: classePelaPalavra(oc)});
    }
  }
  if (!compras.length && !saidas.length) return null;
  if (saidas.length > 1) return null;                      // sem rateio, sem chute
  /* Compra e saída no MESMO DIA a Controladoria lança pelo líquido, em uma
     linha só. Em 10/03/2026 as receptoras tiveram "VENDA DE 05" e "COMPRA DE 02
     POR R$2.000,00 CADA" na mesma data, e o resumo de março publica compras
     zeradas — os R$ 4.000 sumiram dentro da baixa por venda. Quando as pernas
     caem em datas diferentes ela separa: 02/04 a compra de uma receptora do
     Jacques Ribeiro (R$ 1.800) e 20/04 a venda de 38, cada uma na sua linha. A
     linha acumulada do mapa confirma os dois lados — COMPRAS de R$ 4.800, que é
     3.000 de janeiro mais 1.800 de abril, sem os 4.000 de março. */
  const dia = it => {
    const d = it.data instanceof Date ? it.data : new Date(it.data);
    return isNaN(d) ? '' : d.toISOString().slice(0, 10);
  };
  if (compras.length && saidas.length
      && compras.every(c => dia(c.item) === dia(saidas[0].item))) return null;
  const resto = +(liquido - compras.reduce((s, c) => s + c.valor, 0)).toFixed(2);
  const pernas = compras.slice();
  if (saidas.length) {
    pernas.push({...saidas[0], valor: resto,
                 rotulo: 'baixa proporcional do valor do conjunto'});
  } else if (Math.abs(resto) >= 1) {
    return null;    // compra declarada não explica o mês inteiro: não reparte
  }
  return pernas.filter(p => Math.abs(p.valor) >= 0.01);
}

/* sugestão pelo padrão — só sugestão; o registro é o input de quem fecha.
   Dinheiro manda na ordem: renome é tipo 1-Nome e não move saldo, então só
   ganha a sugestão quando o patrimônio ficou igual. E patrimônio é
   cota × valor + comissão — olhar só cota e valor deixava mudança de comissão
   como 'sem_efeito'. Juntas, as duas falhas jogavam R$ 241 mil de janeiro/26
   em causas que o resumo não tem linha pra mostrar. */
function sugere({q0, q1, v0, v1, p0, p1, ren, entrou, saiu, status, categoria, itensLog,
                 historico, receptoras}){
  const st = status || '', cat = categoria || '';
  const oc = norm((itensLog || []).map(x => x.ocorrencia).join(' '));
  const mexeu = Math.abs((p1 || 0) - (p0 || 0)) >= 0.01;
  /* Animal que troca de dono entre um mapa e outro SEM mudar cota nem valor
     não é evento contábil: o fechamento nunca teve essa causa. O que existe é
     diferença de atribuição entre os dois mapas (jan/26: 9 animais que o mapa
     de dez/25 conta como da Carla e o de jan/26 não), e isso se resolve no
     mapa, não virando linha no resumo. Cai em 'sem_efeito' e aparece na coluna
     'O que foi feito' como troca de dono. */
  /* Receptora que ENTRA é compra (o haras informa o valor pago). Receptora que
     SAI pode ser venda ou baixa, e a direção do valor não distingue as duas — em
     jun/26 saíram 3 e a contabilidade lançou os R$ 6.223 em "Baixa mortes e
     doações", porque o log diz DEVOLUÇÃO, não venda. Então quem decide é o log;
     não dizendo nada, o motor não chuta. O valor já vem proporcional: a linha
     agregada carrega o valor do conjunto, então o delta É a fatia das que saíram. */
  if (receptoras) {
    /* O SINAL decide primeiro. Lendo a palavra antes do sinal, março virava
       "compra de -R$ 6.387": o log da linha agregada acumula os eventos do mês
       ("COMPRA DE 02" e devolução juntos) e a palavra COMPRA aparecia num mês
       cujo saldo foi negativo. Entrou valor é compra — o haras informa o preço
       pago. Saiu, o log distingue; devolução e venda caem na MESMA linha de
       baixa por venda (Arthur, 17/09/2026). Saiu sem o log dizer o quê, não
       chuta: vira pergunta na ficha. */
    if (p1 > p0) return 'compra';
    /* Δ zero: a quantidade mudou e o valor não (ou só há ocorrência). Não há o que
       classificar sem o valor — a ficha avisa e quem fecha decide. "VENDEDOR" não é
       venda: out/26 era "COMPRA DE 3 RECEPTORAS ... DO VENDEDOR VALDEMIR". */
    if (!mexeu) return null;
    return /DEVOLU|\bVEND(A|ID|EU)/.test(oc) ? 'venda' : null;
  }
  if (ren && !mexeu) return 'renome';
  if (entrou) return /EMBRI/.test(cat) ? 'embriao' : /NASCEU/.test(oc) ? 'embriao' : 'compra';
  if (saiu || (q0 && !q1)) {
    /* A ordem é a de classePelaPalavra, que já põe reposição e divisão de
       embriões na frente e faz a venda ganhar do óbito. Março/26 só fecha com as
       três juntas: sozinha, a inversão venda-sobre-óbito levava a divergência de
       R$ 22.250 para R$ 58.250, porque faltavam a FEMEA FADA X PALHACO (morte,
       R$ 40.000) e a LOTERIA X FAVACHO (reposição, R$ 18.250). */
    return classePelaPalavra(oc) || (/OBITO/.test(st) ? 'morte' : 'venda');
  }
  /* Cancelamento é ESTORNO: entra na MESMA causa do evento desfeito, com o sinal
     invertido. Venda cancelada devolve cota, então é 'venda' com valor positivo —
     as duas linhas se anulam no resumo, que é o que de fato aconteceu. Sugerir
     'compra' criava uma compra que nunca existiu, e inflava tanto compras quanto
     vendas do mês. */
  const canc = cancelamento(oc);
  if (canc && canc.sentido === 'volta') {
    /* a cota volta: estorno da venda se ela foi neste ano, compra se foi em ano
       anterior (ver anoDaVendaCancelada) */
    return classeDoCancelamento(itensLog, historico) || 'venda';
  }
  if (canc && canc.tipo === 'compra' && canc.sentido === 'sai') return 'compra';
  if (q1 > q0) return 'compra';
  if (q1 < q0) return classePelaPalavra(oc) || 'venda';
  /* Aqui acabavam as regras e o resto virava 'reavaliacao'. Isso não é sugestão,
     é invenção: o Resumo Contábil divulgado tem ZERO reavaliação em fev, mai,
     jun e jul/2026, e nesses meses o motor fabricava exatamente o valor do que
     era outra coisa (jun: os R$ 6.223 que a contabilidade lançou como baixa).
     Reavaliação, quando acontece, é evento próprio e sai na aba REAV. PLANTEL —
     não se deduz de sobra. Sem regra que explique, o motor não sugere: a ficha
     pergunta sem palpite e a movimentação fica FORA do resumo até alguém
     classificar, em vez de entrar calada numa causa errada. */
  /* Reavaliação tem assinatura própria: a COTA fica igual e o VALOR UNITÁRIO
     muda — o animal é o mesmo, a participação é a mesma, só o preço mudou.
     Medido em jan/26: LIBERDADE DA PAO GRANDE X IMPERIO SAPECADO, cota 0,5 nos
     dois meses e valor de 30.000 para 24.000, são os R$ 18.000 que o Resumo
     Contábil publica como "(+/−) Reavaliações". Isto é diferente do que havia
     aqui antes, que era "qualquer sobra vira reavaliação" — aquilo inventava
     causa; isto reconhece uma. As receptoras não passam por aqui: têm regra
     própria acima, senão o valor do agregado mudando viraria reavaliação. */
  if (q1 === q0 && q1 && v1 !== v0) return 'reavaliacao';   // cota 0: valor mudando não mexe em nada
  if (mexeu) return null;
  return 'sem_efeito';
}

/* ================= resumo contábil (YTD, só Carla) =================
   As linhas são AS DA PLANILHA, na mesma ordem e com os mesmos rótulos da aba
   `Resumo Contabil` do mapa (ver tools/seed_plantel_hub.py). O hub reproduz o
   fechamento que já era feito; linha que a planilha não tem, aqui não entra. */
const LINHAS_RESUMO = [
  ['Saldo inicial', null],
  ['(+) Compras', ['compra']],
  ['(+) Produção embriões', ['embriao']],
  ['(−) Baixa vendas', ['venda']],
  ['(−) Baixa mortes e doações', ['morte', 'doacao']],
  ['(+/−) Reavaliações', ['reavaliacao']],
  ['Saldo final', null],
];

/* YTD até o mês ESCOLHIDO, não até onde houver arquivo. O seletor de mês vale
   pra aba inteira: com mar/26 selecionado o resumo mostrava jan a ago e uma
   coluna ANO fechando em agosto — o acumulado não tem como ser de um período
   que quem está olhando não pediu. */
function resumoAno(){
  const meses = Object.keys(ST.meses).filter(m => !ST.mes || m <= ST.mes).sort();
  const out = {};
  for (const m of meses) {
    const ant = mesAnterior(m);
    const d = ST.meses[m], da = ST.meses[ant];
    if (!da) continue;
    const ini = patrMes(ant, 'hpg'), fim = patrMes(m, 'hpg');
    const mv = movimentacaoDoMes(m);
    const causas = {};
    /* o que formou cada causa, animal a animal: é a decomposição que abre ao
       clicar na linha do resumo (a soma dos itens é o número da célula) */
    const itens = {};
    const poe = (classe, it) => (itens[classe] || (itens[classe] = [])).push(it);
    for (const mo of (mv ? mv.movs : [])) {
      if (!mo.delta_carla) continue;
      const dec = ST.decisoes[`${m}|${mo.chave}`];
      const classe = dec ? dec.classe : mo.sugestao;
      // sem decisão e sem sugestão: não entra em causa nenhuma até ser classificada;
      // removida também não (não aconteceu)
      if (!classe || classe === CLASSE_REMOVIDA) continue;
      causas[classe] = +((causas[classe] || 0) + mo.delta_carla).toFixed(2);
      poe(classe, {nome: mo.nome, valor: mo.delta_carla,
                   oc: (mo.log || []).map(x => `${dataBR(x.data)} · ${x.ocorrencia}`)});
    }
    /* lançamento manual entra na causa dele como qualquer outro: é dinheiro que
       aconteceu e que o diff dos arquivos não tinha como ver */
    for (const x of manuaisDoMes(m)) {
      causas[x.classe] = +((causas[x.classe] || 0) + x.valor).toFixed(2);
      poe(x.classe, {nome: x.nome, valor: x.valor, oc: [`lançamento manual${x.nota ? ' · ' + x.nota : ''}`]});
    }
    /* O denominador é o que MOVE saldo: linha sem delta (troca de dono, mudança
       de local) não tem causa para receber e não pode contar como pendência.
       E o numerador é o que tem CAUSA — registrada na mão ou sugerida pelo
       motor —, porque é exatamente esse conjunto que formou os números das
       linhas acima. Contando só as decisões manuais, a linha dizia 0/39 embaixo
       de uma tabela inteira preenchida. */
    const doMes = (mv ? mv.movs : []).filter(mo => mo.delta_carla);
    out[m] = {ini: +ini.toFixed(2), fim: +fim.toFixed(2), causas, itens,
              classificado: doMes.filter(mo => ST.decisoes[`${m}|${mo.chave}`] || mo.sugestao).length,
              total: doMes.length, fechado: mesFechado(m)};
  }
  return out;
}

/* ================= UI ================= */
function topo(){
  const meses = ST.disponiveis.length ? ST.disponiveis : Object.keys(ST.meses).sort();
  // sem <h1> aqui: o cabeçalho do hub já mostra o nome da aba, e repetir era
  // exatamente o tipo de poluição que o painel não precisa
  /* Aberto/fechado fica AQUI, colado no seletor: é propriedade do mês, não da
     Conciliação. Estava lá dentro e simplesmente não era encontrado. */
  const fechado = mesFechado(ST.mes);
  document.getElementById('topo').innerHTML = `
    <div class="ferramentas">
      <label class="mes-sel">Mês
        <select id="selMes">${meses.map(m => `<option value="${m}"${m === ST.mes ? ' selected' : ''}>${rotMes(m)}</option>`).join('')}</select>
      </label>
      ${!ST.mes ? '' : `<span class="tag ${fechado ? '' : 'ok'}">${fechado ? 'fechado' : 'aberto'}</span>
      ${!souEditor ? '' : `<button type="button" class="botao-acao${fechado ? '' : ' primario'}"
        data-mes-status="${ST.mes}:${fechado ? 'abrir' : 'fechar'}">${
        fechado ? 'Reabrir mês' : 'Fechar mês'}</button>`}`}
      ${!souEditor ? '' : `<label class="botao-arquivo">Importar arquivo
        <input type="file" id="arq" accept=".xlsx,.xlsm" hidden>
      </label>`}
      ${!ST.mes ? '' : '<button type="button" class="botao-acao" id="btExporta">Exportar Excel</button>'}
      <span id="statusImp"></span>
    </div>`;
  document.getElementById('selMes').onchange = async e => {
    ST.mes = e.target.value;
    /* o resumo é acumulado ATÉ o mês escolhido, então trocar de mês nele pede o
       período inteiro; nas outras abas bastam o mês e o anterior */
    if (ST.aba === 'resumo') await garanteMeses(ST.disponiveis.filter(m => m <= ST.mes));
    else await garantePar(ST.mes);
    /* Filtro e ordenação são por coluna DAQUELE mês, então trocar de mês limpa
       os dois — mas mantendo a forma {plantel, mov}. Zerando pra {} e {col,dir}
       todo render seguinte morria em Object.entries(undefined), e a tela ficava
       congelada no mês anterior. */
    ST.ordem = {plantel: {col: null, dir: 1}, mov: {col: null, dir: 1}};
    ST.filtros = {plantel: {}, mov: {}};
    ST.pop = null;
    // o topo também: a tag aberto/fechado e o botão são do mês escolhido
    topo(); pinta();
    if (!(ST.mes in ST.cancel)) garanteCancel(ST.mes).then(pinta);
  };
  const arq = document.getElementById('arq');
  if (arq) arq.onchange = importa;
  const bt = document.getElementById('btExporta');
  if (bt) bt.onclick = exportaExcel;
}

/* O mês NÃO é decidido pelo nome do arquivo: a cópia de trabalho do haras se
   chama ..._JUL_26.xlsx enquanto já contém agosto. O nome só sugere; quem
   confirma é quem está importando. */
async function importa(e){
  const f = e.target.files[0];
  if (!f) return;
  const st = document.getElementById('statusImp');
  st.textContent = 'lendo ' + f.name + '…';
  try {
    const d = lerArquivo(await f.arrayBuffer(), f.name);
    st.textContent = '';
    confirmaImport(d, f.name, mesDoArquivo(f.name));
  } catch (err) {
    st.textContent = 'erro: ' + (err.message || err);
  }
  e.target.value = '';
}

function confirmaImport(d, arquivo, mesSugerido){
  const ano = (mesSugerido || ST.mes || '2026').slice(0, 4);
  const ultimo = (d.log || []).reduce((mx, x) => {
    const dt = x.data instanceof Date ? x.data : new Date(x.data);
    return !mx || dt > mx ? dt : mx;
  }, null);
  const caixa = document.getElementById('import');
  caixa.hidden = false;
  caixa.innerHTML = `
    <div><b>${esc(arquivo)}</b> — ${d.linhas.length} animais${d.log.length ? ` · ${d.log.length} ocorrências` : ''}
      ${ultimo ? `<br><span class="log">última ocorrência no arquivo: ${ultimo.toLocaleDateString('pt-BR')}</span>` : ''}</div>
    ${d.temSplit
      ? `<div>Tem as colunas <b>PLANTEL HPG</b> e <b>PLANTEL EDUARDO</b>: entra como
           <b>atribuição de ${rotMes(mesSugerido || ST.mes) || 'mês a definir'}</b> — de quem é cada
           animal naquele mês —, sem virar fechamento.</div>
         <button type="button" id="impAtrib"${mesSugerido || ST.mes ? '' : ' disabled'}>Usar a atribuição</button>`
      : `<label>Mês de fechamento
           <select id="impMes">${MESES_PT.map((r, i) => {
             const m = `${ano}-${String(i + 1).padStart(2, '0')}`;
             return `<option value="${m}"${m === mesSugerido ? ' selected' : ''}>${r}/${ano.slice(2)}</option>`;
           }).join('')}</select></label>
         <label id="impZeroRot" hidden><input type="checkbox" id="impZero"> <span></span></label>
         <button type="button" id="impOk">Processar</button>`}
    <button type="button" id="impNao" class="secundario">Cancelar</button>`;
  const fecha = () => { caixa.hidden = true; caixa.innerHTML = ''; };
  document.getElementById('impNao').onclick = fecha;
  if (d.temSplit) {
    document.getElementById('impAtrib').onclick = async () => {
      fecha();
      document.getElementById('statusImp').textContent =
        'mapa lido — a atribuição Carla/Eduardo sai do próprio arquivo do haras, '
        + 'pelo sufixo; do mapa só entra o Resumo Contábil divulgado';
      pinta();
    };
    return;
  }
  /* Reimportar o mesmo mês: recomeçar do zero é OPÇÃO, desmarcada (Arthur,
     23/11/2026). O caso de marcar é o haras corrigir o plantel no meio do
     fechamento e reenviar — aí a fila volta inteira pra conferir o ajuste. Com a
     rotina estável, reimportar não pode jogar fora o que já foi classificado.
     Só aparece quando o mês escolhido já existe e tem classificação. */
  const selMes = document.getElementById('impMes');
  const nDecDe = m => Object.keys(ST.decisoes).filter(k => k.startsWith(m + '|')).length;
  const jaTem = m => !!ST.meses[m] || ST.disponiveis.includes(m);
  const atualizaZero = () => {
    const m = selMes.value, n = nDecDe(m), rot = document.getElementById('impZeroRot');
    rot.hidden = !(jaTem(m) && n);
    document.getElementById('impZero').checked = false;
    rot.querySelector('span').textContent =
      `recomeçar ${rotMes(m)} do zero (apaga as ${n} classificações e a fila volta inteira)`;
  };
  selMes.onchange = atualizaZero;
  atualizaZero();
  document.getElementById('impOk').onclick = async () => {
    const mes = selMes.value;
    const zerar = jaTem(mes) && nDecDe(mes) > 0 && document.getElementById('impZero').checked;
    /* mês fechado não aceita o arquivo (a RLS do snapshot só grava em mês aberto),
       então reimportar um fechado tem de reabrir antes — e antes de apagar, que
       também só vale em mês aberto */
    const fechado = mesFechado(mes);
    if (fechado || zerar) {
      const avisos = [fechado ? `${rotMes(mes)} está fechado e será reaberto.` : '',
        zerar ? `As ${nDecDe(mes)} classificação(ões) do mês (inclusive lançamentos manuais e `
          + 'removidas) serão apagadas e as movimentações voltam para a fila.' : ''];
      if (!confirm(`Reimportar ${rotMes(mes)}?\n\n${avisos.filter(Boolean).join('\n')}`
                   + `${zerar ? '\n\nNão dá pra desfazer.' : ''}`)) return;
    }
    if (fechado && !(await mudaStatusMes(mes, false))) return;
    if (zerar && !(await reiniciaMes(mes))) return;
    let voltaram = 0;
    if (!zerar && jaTem(mes)) {
      await garantePar(mes);                         // o arquivo velho, pra comparar
      voltaram = await revisaDecisoes(mes, d);       // já troca ST.meses[mes] por d
    }
    ST.meses[mes] = d;
    _comisCache = null;   // a chave do cache é a lista de meses, que não muda numa reimportação
    ST.mes = mes;
    // mês novo entra na lista do seletor sem precisar recarregar a aba
    if (!ST.disponiveis.includes(mes)) ST.disponiveis = [...ST.disponiveis, mes].sort();
    fecha();
    await salvaSnapshot(mes, d, arquivo);
    await garantePar(mes);
    topo(); pinta();
    /* venda não zerada aparece já no import: é a hora de pedir a correção ao
       haras, antes de classificar o mês em cima do arquivo errado */
    const nSemZerar = foraSemZerar(mes).size;
    const msgs = [
      voltaram ? `${voltaram} classificação(ões) voltaram para a fila: a movimentação mudou no arquivo novo` : '',
      nSemZerar ? `${nSemZerar} vendido/óbito/doado/de terceiro sem cota e valor zerados na planilha`
        + ' (linhas em vermelho no Plantel)' : '',
    ].filter(Boolean);
    if (msgs.length) document.getElementById('statusImp').textContent = msgs.join(' · ');
  };
}

/* Reimportar SEM recomeçar mantém as classificações — mas a classificação vale
   para a movimentação que a pessoa VIU. A decisão é gravada por animal (a chave),
   não pelo conteúdo, então o arquivo novo herdava a decisão velha mesmo quando a
   movimentação era outra. Caso real (Arthur, 23/11/2026): PARADIGMA NADIA DA PAO
   GRANDE, out/26, confirmada como venda quando a planilha só trocava o status
   (Δ R$ 0); o haras zerou a cota, o arquivo novo trouxe −R$ 12.000 e a venda caiu
   direto em registradas, sem passar pela fila.

   Aqui a movimentação de cada decisão é comparada antes e depois do arquivo novo
   (Δ, cota, valor, status). Mudou ou sumiu: a decisão sai e o animal
   volta pra fila. Removida compara a linha da planilha, que é o que ela contesta —
   se o haras corrigiu a linha, a remoção pode não valer mais. Lançamento manual
   não vem do arquivo e fica. Troca ST.meses[mes] por `novo`. */
async function revisaDecisoes(mes, novo){
  const velho = ST.meses[mes];
  const pre = mes + '|';
  const minhas = Object.entries(ST.decisoes)
    .filter(([k, x]) => x && k.startsWith(pre) && !ehManual(k.slice(pre.length)));
  if (!velho || !minhas.length) { ST.meses[mes] = novo; _comisCache = null; return 0; }
  /* O LOG fica fora: mudar só o texto das ocorrências não muda a movimentação.
     No V6 de out/26 o haras reescreveu o log do ORFEU MH2 (saíram as duas vendas
     de 30/10, entrou uma troca de local) com Δ, cota e valor iguais — a venda já
     registrada voltava pra fila como se fosse nova. */
  const assina = m => JSON.stringify([m.delta, m.cota_ant, m.cota_atual, m.valor_ant, m.valor_atual,
    norm(m.status)]);
  const assinaturas = () => new Map(((movimentacaoDoMes(mes) || {}).movs || []).map(m => [m.chave, assina(m)]));
  const linhaDe = (dd, k) => {
    const l = dd.linhas.find(x => chaveCom(x, dd.ix) === k);
    return l ? JSON.stringify(['cota', 'valor', 'status', 'local', 'categoria', 'sufixo']
      .map(f => norm(l[dd.ix[f]]))) : '';
  };

  const antes = assinaturas();
  const sai = [];
  for (const [k, x] of minhas) {
    const ch = k.slice(pre.length);
    if (x.classe === CLASSE_REMOVIDA && linhaDe(velho, ch.split('#')[0]) !== linhaDe(novo, ch.split('#')[0])) sai.push(ch);
  }
  const guardadas = {};
  for (const ch of sai) { guardadas[ch] = ST.decisoes[pre + ch]; delete ST.decisoes[pre + ch]; }
  ST.meses[mes] = novo; _comisCache = null;
  const depois = assinaturas();
  for (const [k, x] of minhas) {
    const ch = k.slice(pre.length);
    if (x.classe === CLASSE_REMOVIDA || ch in guardadas) continue;
    if (!depois.has(ch) || depois.get(ch) !== antes.get(ch)) {
      guardadas[ch] = ST.decisoes[k]; delete ST.decisoes[k]; sai.push(ch);
    }
  }
  if (!sai.length) return 0;
  const c = sb();
  if (c) {
    const { error } = await c.from('plantel_mov_classificacao').delete().eq('mes', mes).in('chave', sai);
    if (error) {
      Object.assign(ST.decisoes, Object.fromEntries(Object.entries(guardadas).map(([ch, x]) => [pre + ch, x])));
      alert('o arquivo entrou, mas as classificações que mudaram não voltaram pra fila: ' + error.message);
      return 0;
    }
  }
  return sai.length;
}

async function salvaSnapshot(mes, d, arquivo){
  const c = sb();
  if (!c) return;
  const pacote = {
    mes, arquivo,
    linhas: {cab: d.cab, ix: d.ix, rows: d.linhas},
    log: d.log.map(x => ({...x, data: (x.data instanceof Date ? x.data : new Date(x.data)).toISOString()})),
  };
  // 1) tabela: registro durável do fechamento
  /* supabase-js devolve o erro em vez de lançar: sem olhar `error`, a recusa
     da RLS passava em silêncio e o mês parecia importado */
  try {
    const { error } = await c.from('plantel_snapshot').upsert({...pacote, atribuicao: {}}, {onConflict: 'mes'});
    if (error) throw error;
  } catch (err) {
    console.warn('[plantel] snapshot não gravado', err.message || err);
    alert('o mês não foi gravado no banco: ' + (err.message || err));
  }
  // 2) arquivo: é o que a aba lê depois. Falhar aqui não perde dado — a leitura
  //    cai pra tabela —, mas tira a velocidade, então avisa alto.
  try {
    const corpo = new Blob([JSON.stringify(pacote)], {type: 'application/json'});
    const { error } = await c.storage.from(balde())
      .upload(arqDoMes(mes), corpo, {upsert: true, contentType: 'application/json'});
    if (error) throw error;
  } catch (err) {
    console.warn('[plantel] arquivo do mês não gravado', err.message || err);
    document.getElementById('statusImp').textContent =
      'mês salvo, mas o arquivo rápido não subiu: ' + (err.message || err);
  }
}

/* `linhas` no banco é autocontido: {cab, ix, rows}. O cabeçalho e o mapa de
   colunas viajam junto com as linhas porque a planilha do haras muda de layout
   entre versões — guardar só as linhas obrigaria a tela a adivinhar em que
   coluna está o quê. Formato antigo (array puro) ainda é aceito. */
function normalizaSnapshot(r){
  const bruto = r.linhas;
  const pacote = Array.isArray(bruto) ? {rows: bruto, cab: [], ix: {}} : (bruto || {});
  return {
    arquivo: r.arquivo,
    cab: pacote.cab || [],
    ix: pacote.ix || {},
    linhas: pacote.rows || [],
    liberado: pacote.liberado || null,   // Resumo Contábil que foi divulgado
    log: (r.log || []).map(x => ({...x, data: new Date(x.data)})),
    temSplit: (pacote.ix || {}).hpgCota >= 0,
  };
}

/* ---------- leitura: arquivo no bucket, não consulta no banco ----------

   A aba fazia `select('mes,arquivo,linhas,log')` SEM filtro: trazia todos os
   meses do Postgres, que tinha de ler o JSONB, converter pra texto e streamar
   pela API — sem CDN e com trabalho de banco por byte. As abas rápidas do hub
   (semanal, comitê, e o indicadores no P&C) fazem outra coisa: URL assinada +
   GET de objeto estático servido pela borda (assets/auth.js, loadData).

   Agora é o mesmo caminho: um arquivo por mês, `plantel.<AAAA-MM>.json`, e só
   os meses que a tela precisa. Abrir a aba carrega DOIS — o mês e o anterior,
   porque a movimentação compara os dois. O resto entra sob demanda.

   A tabela continua gravada e serve de fallback: mês que ainda não tem arquivo
   (os que existiam antes desta mudança) é lido dela, sem o usuário perceber. */

const balde = () => { try { return window.parent.HUB_BUCKET || 'hpg-data'; } catch (e) { return 'hpg-data'; } };
const arqDoMes = m => `plantel.${m}.json`;

/* Assina TODOS os meses pedidos numa chamada e baixa em paralelo.

   Era uma `createSignedUrl` por mês, e cada uma é uma ida ao servidor: abrir a
   aba virava lista + 2 assinaturas + 2 downloads, em série. Isso ficou MAIS
   lento que a consulta única de antes, mesmo trazendo um oitavo do dado — o
   custo aqui é número de idas e voltas, não byte. Com `createSignedUrls` (no
   plural) é uma assinatura só para todos. */
async function baixaMeses(lista){
  const c = sb();
  if (!c || !lista.length) return {};
  const out = {};
  try {
    const { data, error } = await c.storage.from(balde())
      .createSignedUrls(lista.map(arqDoMes), 60);
    if (error || !data) return out;
    await Promise.all(data.map(async it => {
      if (!it || it.error || !it.signedUrl) return;
      const m = /plantel\.(\d{4}-\d{2})\.json/.exec(it.path || '');
      if (!m) return;
      /* cache-busting pelo mesmo motivo do porteiro: o CDN na frente do bucket
         serve HIT mesmo com 'no-store' no objeto, e um mês reimportado podia
         ficar preso na borda parecendo cache do navegador. */
      const url = it.signedUrl + (it.signedUrl.includes('?') ? '&' : '?') + 'cb=' + Date.now();
      try {
        const res = await fetch(url, {cache: 'no-store'});
        if (res.ok) out[m[1]] = normalizaSnapshot(await res.json());
      } catch (e) { /* esse mês cai pro fallback da tabela */ }
    }));
  } catch (e) { /* idem */ }
  return out;
}

async function baixaMesDaTabela(mes){
  const c = sb();
  if (!c) return null;
  try {
    const { data } = await c.from('plantel_snapshot')
      .select('mes,arquivo,linhas,log').eq('mes', mes).maybeSingle();
    return data ? normalizaSnapshot(data) : null;
  } catch (e) { return null; }
}

/* Garante que os meses pedidos estão em ST.meses. Arquivo primeiro, tabela
   depois — e o que não existe em lugar nenhum simplesmente não entra. */
async function garanteMeses(lista){
  const faltam = [...new Set(lista)].filter(m => m && !ST.meses[m]);
  if (!faltam.length) return;
  const doBucket = await baixaMeses(faltam);
  Object.assign(ST.meses, doBucket);
  // só quem não tem arquivo vai à tabela (mês antigo, antes do backfill)
  const resto = faltam.filter(m => !ST.meses[m]);
  await Promise.all(resto.map(async m => {
    const d = await baixaMesDaTabela(m);
    if (d) ST.meses[m] = d;
  }));
}

/* O mês e o anterior: é o par que a aba Movimentações precisa pra existir — e,
   atrás deles, o que a linha EFETIVA do anterior pedir. Movimentação removida num
   mês troca a linha dele pela efetiva do mês de antes (paresEfetivos), e sem esse
   mês na memória a troca não acontecia: a RELIQUIA DA TERRA BRAVA foi removida em
   set/26 (o haras zerou o valor por engano) e, com out/26 aberto e ago/26 fora da
   memória, set voltava a valer R$ 0 e o valor que o haras corrigiu em outubro
   virava +R$ 7.800 de reavaliação na fila. O resumo carrega todos os meses, por
   isso lá o número estava certo. O mês antes do anterior entra sempre porque a
   ocorrência posterior do anterior lê o arquivo dele. */
async function garantePar(mes){
  const a1 = mesAnterior(mes);
  await garanteMeses([mes, a1, mesAnterior(a1)]);
  const primeiro = ST.disponiveis[0] || a1;
  for (let m = a1; m > primeiro && chavesRemovidas(m).size; ) {
    m = mesAnterior(m);
    await garanteMeses([mesAnterior(m)]);
  }
}

/* ================= cancelamentos do financeiro (check) =================

   Relatório mensal de títulos cancelados que a Controladoria tira do financeiro:
   "MM- Cancelamentos Haras - <Mês> AA.xls" e "MM- Cancelamentos Eduardo - ...", em
   RELATORIOS - OPERAÇÃO HARAS E FAZENDA PG\<ano>\Planilhas Auxiliares para
   fechamento HPG\Base - DRE Haras\4 - Cancelamentos (Arthur, 24/11/2026).

   Cada parcela traz a Dt. EMISSÃO — a data da venda original — e a Dt. BAIXA — o
   cancelamento. É o que decide estorno × compra (ver classeDoCancelamento) sem
   depender de o haras escrever o comprador no log: o LATINO DA PAO GRANDE (CARLA)
   de out/26 saiu como estorno porque o log listava quatro nomes que o motor não
   lia, e o financeiro mostra as quatro vendas emitidas em 16/02/2023 — compra.

   O arquivo é .xls (BIFF), que o xlsx.mini da página não lê; o leitor completo
   (assets/vendor/xlsx.full.min.js, mesma 0.20.3) só é baixado ao importar. O que
   se grava é o resumo por contrato, em `plantel.<AAAA-MM>.cancelamentos.json` —
   o prefixo `plantel.<mês>` faz valer a mesma policy do bucket (hub_can('plantel'),
   mês fechado não recebe escrita). Reimportar o mesmo arquivo substitui o dele. */
const arqCancel = m => `plantel.${m}.cancelamentos.json`;
let _xlsCompleto = null;
function garanteXlsCompleto(){
  if (_xlsCompleto) return _xlsCompleto;
  _xlsCompleto = new Promise((ok, erro) => {
    const s = document.createElement('script');
    s.src = 'assets/vendor/xlsx.full.min.js?v=0.20.3';
    s.onload = () => ok();
    s.onerror = () => { _xlsCompleto = null; erro(new Error('não carregou o leitor de .xls')); };
    document.head.appendChild(s);
  });
  return _xlsCompleto;
}

// data local (a planilha grava meia-noite de Brasília): ISO puro, sem fuso
const dataISO = v => {
  const d = v instanceof Date ? v : new Date(v);
  return isNaN(d) ? '' : `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
};
const isoBR = s => s ? s.split('-').reverse().join('/') : '';

/* Dois layouts: até jul/26 o relatório é AGRUPADO ("Nome da pessoa : X" e
   "Observação : ..." em linhas próprias, com o total entre parênteses no fim, e as
   parcelas embaixo); de ago/26 em diante é tabela plana, uma parcela por linha
   com pessoa e observação nas colunas. As parcelas viram CONTRATOS: mesma pessoa,
   mesma emissão, mesma observação. */
function lerCancelamentos(buf){
  const wb = XLSX.read(buf, {cellDates: true});
  const a = XLSX.utils.sheet_to_json(wb.Sheets[wb.SheetNames[0]], {header: 1, raw: true, defval: null});
  const iCab = a.findIndex(r => (r || []).some(c => /^DT\. EMISS/.test(norm(c))));
  if (iCab < 0) throw new Error('não achei o cabeçalho (Dt. emissão) — é o relatório de cancelamentos?');
  const cab = a[iCab].map(norm);
  const col = re => cab.findIndex(c => re.test(c));
  const iPes = col(/^NOME DA PESSOA/), iEmi = col(/^DT\. EMISS/), iBx = col(/^DT\. BAIXA/),
        iVl = col(/^VL\. LIQ/), iNat = col(/^NATUREZA/), iObs = col(/^OBSERVA/);
  const limpa = s => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  const semTotal = s => s.replace(/\s*\(\s*-?[\d.,]+\s*\)\s*$/, '');
  let pessoa = '', obs = '';
  const contratos = new Map();
  for (const r of a.slice(iCab + 1)) {
    if (!r) continue;
    for (const c of r) {
      const s = limpa(c);
      const p = /^Nome da pessoa\s*:\s*(.*)$/i.exec(s);
      if (p) { pessoa = semTotal(p[1]); obs = ''; }
      const o = /^Observa\S*\s*:\s*(.*)$/i.exec(s);
      if (o) obs = semTotal(o[1]);
    }
    const emi = r[iEmi], bx = r[iBx];
    if (!(emi instanceof Date) || !(bx instanceof Date)) continue;
    const k = {
      pessoa: iPes >= 0 && r[iPes] ? limpa(r[iPes]) : pessoa,
      emissao: dataISO(emi),
      obs: iObs >= 0 && r[iObs] != null ? limpa(r[iObs]) : obs,
      natureza: iNat >= 0 ? limpa(r[iNat]) : '',
    };
    const chaveK = [k.pessoa, k.emissao, k.obs, k.natureza].join('|');
    const atual = contratos.get(chaveK) || {...k, baixa: '', parcelas: 0, valor: 0};
    atual.parcelas += 1;
    atual.valor = +(atual.valor + num(r[iVl])).toFixed(2);
    if (dataISO(bx) > atual.baixa) atual.baixa = dataISO(bx);
    contratos.set(chaveK, atual);
  }
  return [...contratos.values()];
}

// o mês do arquivo é o mês em que a maioria das parcelas foi baixada
function mesDosCancelamentos(contratos){
  const n = {};
  for (const k of contratos) n[k.baixa.slice(0, 7)] = (n[k.baixa.slice(0, 7)] || 0) + k.parcelas;
  return Object.entries(n).sort((x, y) => y[1] - x[1])[0][0];
}

async function baixaCancel(mes){
  const c = sb();
  if (!c) return null;
  try {
    const { data, error } = await c.storage.from(balde()).createSignedUrl(arqCancel(mes), 60);
    if (error || !data || !data.signedUrl) return null;
    const url = data.signedUrl + (data.signedUrl.includes('?') ? '&' : '?') + 'cb=' + Date.now();
    const res = await fetch(url, {cache: 'no-store'});
    return res.ok ? await res.json() : null;
  } catch (e) { return null; }
}
async function garanteCancel(mes){
  if (!mes || mes in ST.cancel) return;
  ST.cancel[mes] = await baixaCancel(mes);
}

async function importaCancel(e){
  const files = [...(e.target.files || [])];
  e.target.value = '';
  if (!files.length) return;
  const st = document.getElementById('statusImp');
  try {
    st.textContent = 'carregando o leitor de .xls…';
    await garanteXlsCompleto();
    const porMes = {};
    for (const f of files) {
      st.textContent = 'lendo ' + f.name + '…';
      const contratos = lerCancelamentos(await f.arrayBuffer());
      if (!contratos.length) throw new Error(f.name + ': nenhum título cancelado no arquivo');
      const mes = mesDosCancelamentos(contratos);
      (porMes[mes] = porMes[mes] || []).push({nome: f.name, contratos});
    }
    const c = sb();
    for (const [mes, lista] of Object.entries(porMes)) {
      if (mesFechado(mes)) throw new Error(`${rotMes(mes)} está fechado — reabra o mês para importar`);
      await garanteCancel(mes);
      const atual = ST.cancel[mes] || {arquivos: {}};
      for (const x of lista) {
        atual.arquivos[x.nome] = {importado_em: new Date().toISOString(), por: eu(), contratos: x.contratos};
      }
      if (c) {
        const corpo = new Blob([JSON.stringify(atual)], {type: 'application/json'});
        const { error } = await c.storage.from(balde())
          .upload(arqCancel(mes), corpo, {upsert: true, contentType: 'application/json'});
        if (error) throw error;
      }
      ST.cancel[mes] = atual;
    }
    st.textContent = 'cancelamentos importados: ' + Object.entries(porMes)
      .map(([m, l]) => `${rotMes(m)} (${l.length} arquivo${l.length > 1 ? 's' : ''})`).join(' · ');
    pinta();
  } catch (err) {
    st.textContent = '';
    alert('cancelamentos não importados: ' + (err.message || err));
  }
}

/* Contrato -> animal. O nome sai da OBSERVAÇÃO ("0,63% LATINO DA PAO GRANDE - XIII
   LEILAO ..."), casado com os nomes do plantel do mês sem o marcador (CARLA)/
   (EDUARDO) — o mais longo que couber. Embrião a coletar, cobertura, rateio,
   óvulo e sêmen não são linha do plantel e ficam fora (o "EMBRIAO A COLETAR HORAH
   DA PAO GRANDE" casaria com a égua). O lado sai do arquivo/natureza: o relatório
   do Eduardo e a natureza "(EDUARDO)" são da linha dele; o resto, da Carla. */
const baseNome = nome => norm(nome).replace(/\s*\([A-Z ]+\)\s*$/, '');
const RX_CANCEL_FORA = /EMBRIAO|COBERTURA|RATEIO|OVULO|SEMEN|DESPESA/;
const _cancelAgrup = new WeakMap();
function cancelPorAnimal(mes){
  const dados = ST.cancel[mes], d = ST.meses[mes];
  if (!dados || !d) return null;
  const cache = _cancelAgrup.get(dados);
  if (cache && cache.d === d) return cache.out;
  const nomes = [...new Set(linhasEfetivasIx(mes).map(p => baseNome(p.l[p.ix.nome])))]
    .filter(n => n.length >= 5 && !ehLinhaReceptoras(n))
    .sort((x, y) => y.length - x.length)
    .map(n => ({n, rx: new RegExp(`(^|[^A-Z0-9])${n.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}([^A-Z0-9]|$)`)}));
  const grupos = new Map();
  for (const [arq, x] of Object.entries(dados.arquivos || {})) {
    for (const k of x.contratos || []) {
      const o = norm(k.obs), nat = norm(k.natureza);
      if (RX_CANCEL_FORA.test(o) || RX_CANCEL_FORA.test(nat)) continue;
      const achado = nomes.find(z => z.rx.test(o));
      if (!achado) continue;
      const lado = /EDUARDO/.test(norm(arq)) || /\(EDUARDO\)/.test(nat) ? 'eduardo' : 'hpg';
      const anoVenda = +k.emissao.slice(0, 4), anoBaixa = +k.baixa.slice(0, 4);
      const g = [achado.n, lado, anoVenda].join('|');
      const atual = grupos.get(g) || {animal: achado.n, lado, anoVenda, anoBaixa, emissao: k.emissao,
                                     baixa: k.baixa, pessoas: [], valor: 0, parcelas: 0};
      if (!atual.pessoas.includes(k.pessoa)) atual.pessoas.push(k.pessoa);
      atual.valor = +(atual.valor + k.valor).toFixed(2);
      atual.parcelas += k.parcelas;
      if (k.emissao < atual.emissao) atual.emissao = k.emissao;
      if (k.baixa > atual.baixa) { atual.baixa = k.baixa; atual.anoBaixa = anoBaixa; }
      grupos.set(g, atual);
    }
  }
  const out = [...grupos.values()];
  _cancelAgrup.set(dados, {d, out});
  return out;
}

/* O cruzamento. Para cada venda cancelada: venda do MESMO ano do cancelamento é
   estorno (venda), de ano anterior é compra. A movimentação do animal que
   devolveu cota (Δ > 0) tem de estar nessa classe — decisão gravada ou, sem ela,
   a sugestão. Sem movimentação: se o animal está com cota 0 o cancelamento é só
   do recebível (ação judicial de animal já baixado — NAVE ago/26, LACO set/26);
   senão o haras não devolveu a cota. E o inverso: cancelamento que o plantel
   mostra e o financeiro não tem. */
function checaCancelamentos(mes, mv){
  const grupos = cancelPorAnimal(mes);
  if (!grupos) return null;
  mv = mv || movimentacaoDoMes(mes);
  const movs = mv ? mv.movs : [];
  const classe = m => (ST.decisoes[`${mes}|${m.chave}`] || {}).classe || m.sugestao || null;
  const pares = linhasEfetivasIx(mes);
  const linhas = grupos.map(g => {
    const doAnimal = movs.filter(m => baseNome(m.nome) === g.animal);
    const doLado = doAnimal.filter(m => m.dono === g.lado);
    const alvo = (doLado.length ? doLado : doAnimal).filter(m => m.delta > 0);
    const esperado = g.anoVenda === g.anoBaixa ? 'venda' : 'compra';
    if (alvo.length) {
      const cls = alvo.map(classe);
      return {...g, esperado, movs: alvo, hub: [...new Set(cls.map(c => c || 'sem classe'))].join(', '),
              sit: cls.every(c => c === esperado) ? 'confere' : 'diverge'};
    }
    const linhasAnimal = pares.filter(p => baseNome(p.l[p.ix.nome]) === g.animal);
    const ladoL = linhasAnimal.filter(p => donoDaLinha(p.l, p.ix) === g.lado);
    const cota = (ladoL.length ? ladoL : linhasAnimal).reduce((s, p) => s + num(p.l[p.ix.cota]), 0);
    return {...g, esperado, movs: [], hub: '—', sit: cota ? 'sem_mov' : 'cota0'};
  });
  const cobertos = new Set(linhas.flatMap(l => l.movs.map(m => m.chave)));
  const soPlantel = movs.filter(m => m.delta > 0 && !cobertos.has(m.chave)
    && (m.log || []).some(x => { const c = cancelamento(x.ocorrencia); return c && c.sentido === 'volta'; }));
  return {linhas, soPlantel, arquivos: Object.keys((ST.cancel[mes] || {}).arquivos || {})};
}

/* Quais meses existem, sem baixar nenhum. Vem da listagem do bucket (barata) e
   se completa com a tabela, que ainda tem os meses sem arquivo. */
async function listaMeses(){
  const c = sb();
  if (!c) return [];
  const achados = new Set(Object.keys(ST.meses));
  try {
    const { data } = await c.storage.from(balde()).list('', {limit: 1000});
    for (const o of data || []) {
      const m = /^plantel\.(\d{4}-\d{2})\.json$/.exec(o.name || '');
      if (m) achados.add(m[1]);
    }
  } catch (e) { /* sem listagem, a tabela resolve abaixo */ }
  /* A tabela só é consultada quando o bucket não devolveu nada: depois do
     backfill ela diria exatamente o mesmo, e a consulta extra custava uma ida e
     volta na abertura de toda sessão. */
  if (!achados.size) {
    try {
      const { data } = await c.from('plantel_snapshot').select('mes');
      for (const r of data || []) achados.add(r.mes);
    } catch (e) { /* idem */ }
  }
  return [...achados].sort();
}

async function carregaDecisoes(){
  const c = sb();
  if (!c) return;
  try {
    const { data } = await c.from('plantel_mov_classificacao')
      .select('mes,chave,classe,nota,autor,nome,valor');
    for (const r of data || []) ST.decisoes[`${r.mes}|${r.chave}`] = r;
  } catch (err) { console.warn('[plantel] decisões não carregadas', err.message || err); }
  try {
    const { data } = await c.from('plantel_mes_status').select('mes,fechado');
    for (const r of data || []) ST.statusMes[r.mes] = !!r.fechado;
  } catch (err) { console.warn('[plantel] status dos meses não carregado', err.message || err); }
}

/* Fecha ou reabre o mês. Reabrir NÃO apaga nada: o mês volta a aceitar registro
   com tudo que já foi classificado no lugar — é ajuste, não recomeço (pra
   recomeçar existe o limpar, ao lado). */
async function mudaStatusMes(mes, fechado){
  const c = sb();
  if (c) {
    const { error } = await c.from('plantel_mes_status')
      .upsert({mes, fechado}, {onConflict: 'mes'});
    if (error) { alert('não deu pra mudar o status do mês: ' + error.message); return false; }
  }
  ST.statusMes[mes] = fechado;
  return true;
}

/* ---------- lançamento manual ----------
   Animal que o arquivo do haras ainda não tem (compra recém-fechada, por
   exemplo) não aparece no diff entre dois meses, então o cálculo não o inventa.
   Aqui a pessoa lança: nome, classe e valor. A chave começa com 'MANUAL:' —
   não colide com chave de animal, que é NOME|LETRA. */
const ehManual = chave => String(chave || '').startsWith('MANUAL:');

async function lancaManual(mes, nome, classe, valor, nota){
  const chave = 'MANUAL:' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
  const k = `${mes}|${chave}`;
  const linha = {mes, chave, classe, nome, valor, nota: nota || null,
                 autor: eu() || '(local)'};
  ST.decisoes[k] = linha;
  const c = sb();
  if (c) {
    const { error } = await c.from('plantel_mov_classificacao')
      .upsert({mes, chave, classe, nome, valor, nota: nota || null}, {onConflict: 'mes,chave'});
    if (error) { delete ST.decisoes[k]; alert('não gravou: ' + error.message); return false; }
  }
  return true;
}

/* Lançamentos manuais do mês, no formato que o resto da tela já entende. */
const manuaisDoMes = mes => Object.entries(ST.decisoes)
  .filter(([k, d]) => k.startsWith(mes + '|') && ehManual(k.slice(mes.length + 1)) && d)
  .map(([k, d]) => ({chave: k.slice(mes.length + 1), nome: d.nome || '(sem nome)',
                     classe: d.classe, valor: num(d.valor), nota: d.nota, autor: d.autor}));

async function registra(mes, mov, classe, nota){
  const k = `${mes}|${mov.chave}`, antes = ST.decisoes[k];
  ST.decisoes[k] = {classe, nota, autor: eu() || '(local)', nome: mov.nome};
  const c = sb();
  if (c) {
    const { error } = await c.from('plantel_mov_classificacao')
      .upsert({mes, chave: mov.chave, classe, nota: nota || null, nome: mov.nome}, {onConflict: 'mes,chave'});
    /* banco recusou: desfazer o estado local. Sem isto a linha ficava verde de
       'registrada' na tela e vazia no banco — o alerta aparecia, a pessoa
       seguia, e o registro só sumia no próximo carregamento da aba. */
    if (error) {
      if (antes) ST.decisoes[k] = antes; else delete ST.decisoes[k];
      alert('não gravou: ' + error.message);
      return false;
    }
  }
  return true;
}

/* Apaga TODAS as decisões do mês e recomeça. Existe porque quem roda o
   fechamento pela primeira vez classifica meia dúzia testando, percebe que o
   critério estava errado e quer o mês limpo — reclassificar item por item para
   um valor que também não vale não é recomeçar. O banco só deixa em mês aberto
   (policy pmc_delete). */
async function reiniciaMes(mes){
  const c = sb();
  if (c) {
    const { error } = await c.from('plantel_mov_classificacao').delete().eq('mes', mes);
    if (error) { alert('não deu pra reiniciar: ' + error.message); return false; }
  }
  for (const k of Object.keys(ST.decisoes)) if (k.startsWith(mes + '|')) delete ST.decisoes[k];
  return true;
}

/* ---------- filtro por seleção (estilo planilha) ----------
   Era uma caixa de texto por coluna: pra ver DOIS valores ao mesmo tempo
   (garanhão e matriz, venda e morte) não havia jeito — texto casa um padrão só,
   e ninguém adivinha a grafia exata do que está na célula. Agora cada coluna
   abre a lista dos valores que existem nela, com caixa de seleção.
   O menu mora FORA de #painel: o painel inteiro é redesenhado a cada marcação,
   e um menu desenhado dentro dele morria no primeiro clique. */

/* aplica os filtros da aba. `pular` deixa uma coluna de fora — é assim que a
   lista de uma coluna continua oferecendo os valores dela mesma depois de
   marcar alguns (senão sobrava só o que já estava marcado, e não dava pra
   ampliar a seleção sem limpar tudo). */
function aplicaFiltros(itens, qual, txtDe, pular){
  for (const [ci, sel] of Object.entries(ST.filtros[qual] || {})) {
    const i = +ci;
    if (!sel || !sel.length || i === pular) continue;
    const set = new Set(sel);
    itens = itens.filter(it => set.has(txtDe(it, i)));
  }
  return itens;
}

function opcoesDe(itens, qual, txtDe, ordDe, i){
  const m = new Map();
  for (const it of aplicaFiltros(itens, qual, txtDe, i)) {
    const t = txtDe(it, i), o = m.get(t);
    if (o) o.n++; else m.set(t, {n: 1, ord: ordDe(it, i)});
  }
  // valor marcado que sumiu da base continua na lista, senão não dá pra desmarcar
  for (const v of ST.filtros[qual][i] || []) if (!m.has(v)) m.set(v, {n: 0, ord: v});
  return [...m.entries()].sort((a, b) =>
    typeof a[1].ord === 'number' && typeof b[1].ord === 'number'
      ? a[1].ord - b[1].ord
      : String(a[0]).localeCompare(String(b[0]), 'pt-BR', {numeric: true}));
}

/* O filtro mora NO cabeçalho, ao lado do nome da coluna — é onde a planilha
   põe e onde a mão procura. A linha extra de caixas embaixo do cabeçalho saía
   cara duas vezes: ocupava altura e, por ter largura mínima própria, esticava
   coluna estreita (QTDE, LETRA, SEXO) muito além do texto que mostra. O que
   está filtrado é dito ACIMA da tabela, em etiqueta, não dentro da coluna. */
/* Funil, e não "▾": o triângulo ao lado do ▲/▼ da ordenação lia como a direção da
   classificação, e ninguém achava o filtro (Arthur, 06/10/2026). Aceso = coluna filtrada. */
const FUNIL = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 3h11l-4.3 5.3v4.4l-2.4 1.2V8.3z"/></svg>';
function iconeFiltro(qual, i, rot){
  const sel = ST.filtros[qual][i] || [];
  return `<button type="button" class="fbtn${sel.length ? ' on' : ''}" data-fb="${qual}:${i}"`
    + ` title="Filtrar ${esc(rot)}" aria-label="Filtrar ${esc(rot)}">${FUNIL}</button>`;
}

function cabFiltro(qual, i, rot, ehNum, ordem){
  const seta = ordem.col === i ? (ordem.dir > 0 ? ' ▲' : ' ▼') : '';
  return `<th data-ord="${qual}:${i}" class="${ehNum ? '' : 'l'}${ordem.col === i ? ' ord' : ''}">`
    + `<span class="th-in"><span class="th-rot">${esc(rot)}${seta}</span>`
    + `${iconeFiltro(qual, i, rot)}</span></th>`;
}

/* etiquetas do que está filtrado, acima da tabela: sem elas o filtro some de
   vista assim que o menu fecha — só o ícone aceso denuncia, e ícone aceso em
   coluna que rolou pra fora da tela não denuncia nada. */
function chipsFiltro(qual){
  const ctx = ST.ctx[qual] || {rotulos: {}};
  const ativos = Object.entries(ST.filtros[qual]).filter(([, v]) => v && v.length);
  if (!ativos.length) return '';
  return `<div class="chips">${ativos.map(([ci, v]) => {
      /* os VALORES, não a contagem: '2 itens' obriga a abrir o menu de novo pra
         lembrar o que está filtrado, que é justamente o que a etiqueta existe
         pra evitar. Lista inteira enquanto couber; passou disso, mostra os
         primeiros e diz quantos sobraram (o title traz todos). */
      let txt = v.join('; ');
      if (txt.length > 64) {
        const cabem = [];
        let n = 0;
        for (const x of v) {
          if (n + String(x).length > 52 && cabem.length) break;
          cabem.push(x); n += String(x).length + 2;
        }
        txt = cabem.join('; ') + ` +${v.length - cabem.length}`;
      }
      return `<span class="chip" title="${esc(v.join('; '))}">`
        + `<b>${esc(ctx.rotulos[ci] || '')}</b><span class="chip-v">(${esc(txt)})</span>`
        + `<button type="button" data-fx="${qual}:${ci}" title="remover">×</button></span>`;
    }).join('')}<button type="button" class="chip-limpa" data-fzerar="${qual}">limpar tudo</button></div>`;
}

function pintaPop(){
  const el = document.getElementById('fpop');
  if (!el) return;
  const ctx = ST.pop ? ST.ctx[ST.pop.qual] : null;
  if (!ST.pop || !ctx) { el.hidden = true; el.innerHTML = ''; return; }
  const {qual, col, busca} = ST.pop;
  const opts = opcoesDe(ctx.base, qual, ctx.txtDe, ctx.ordDe, col);
  const sel = new Set(ST.filtros[qual][col] || []);
  const b = norm(busca || '');
  const vis = b ? opts.filter(([t]) => norm(t).includes(b)) : opts;
  el.hidden = false;
  el.innerHTML = `
    <div class="fpop-cab">${esc(ctx.rotulos[col] || '')}</div>
    <input class="fpop-busca" id="fpopBusca" placeholder="buscar…" value="${esc(busca || '')}">
    <div class="fpop-acoes">
      <button type="button" data-fpop="todos">marcar ${vis.length}</button>
      <button type="button" data-fpop="nenhum">desmarcar</button>
      <button type="button" data-fpop="fecha">fechar</button>
    </div>
    <div class="fpop-lista">${vis.map(([t, o]) =>
      `<label><input type="checkbox" data-fv="${esc(t)}"${sel.has(t) ? ' checked' : ''}>`
      + `<span class="fpop-txt">${esc(t) || '<i>(vazio)</i>'}</span>`
      + `<span class="fpop-n">${o.n}</span></label>`).join('')
      || '<div class="fpop-vazio">nada encontrado</div>'}</div>`;
  posPop();
  if (ST.pop.foco) {
    const bs = document.getElementById('fpopBusca');
    if (bs) { bs.focus(); bs.setSelectionRange(bs.value.length, bs.value.length); }
  }
}

/* o menu é fixed e se pendura no botão da coluna; como o painel é redesenhado
   inteiro a cada marcação, a posição é recalculada depois de cada pintura */
function posPop(){
  const el = document.getElementById('fpop');
  if (!ST.pop || !el || el.hidden) return;
  const b = document.querySelector(`[data-fb="${ST.pop.qual}:${ST.pop.col}"]`);
  if (!b) { ST.pop = null; el.hidden = true; el.innerHTML = ''; return; }
  const r = b.getBoundingClientRect(), larg = el.offsetWidth || 250, alt = el.offsetHeight || 300;
  el.style.left = Math.max(6, Math.min(r.left, window.innerWidth - larg - 6)) + 'px';
  el.style.top = Math.max(6, Math.min(r.bottom + 4, window.innerHeight - alt - 6)) + 'px';
}

function marcaValor(qual, col, valor, ligado){
  const atual = new Set(ST.filtros[qual][col] || []);
  if (ligado) atual.add(valor); else atual.delete(valor);
  if (atual.size) ST.filtros[qual][col] = [...atual];
  else delete ST.filtros[qual][col];
}

/* ---------- aba Plantel: todas as colunas, filtro e ordenação por coluna ---------- */
/* Plantel: as colunas são as do arquivo, na ordem dele, menos as de OCULTAS.
   Filtro e ordenação por coluna, como na planilha. Vale pra tela e pro Excel. */
/* Fora da tabela (18/11/2026): safra, registro, chip, letra, notas de avaliação
   (GIAN - <data>; o VALOR ... GIANFRANCO fica), condição atual/final, as duas DATA
   delas e período. Só some da vista: LETRA segue na chave do animal. */
const OCULTAS = /^(SAFRA|REGISTRO|CHIP|LETRA|CONDICAO (ATUAL|FINAL)|DATA$|PERIODO|GIAN\b)/;
/* o rótulo do haras é 'COMISSÃO (ZERAR SEMPRE QUE HOUVER REAVALIAÇÃO)' e, com o
   cabeçalho sem quebra, alargava a coluna inteira */
const rotuloCurto = r => /^COMISS/.test(norm(r)) ? 'COMISSÃO' : r;
function colunasDoMes(d){
  return d.cab.map((r, i) => [i, String(r == null ? '' : r).replace(/\s+/g, ' ').trim()])
    .filter(([, r]) => r && !OCULTAS.test(norm(r)))
    .map(([i, r]) => [i, rotuloCurto(r)]);
}

function painelPlantel(){
  const d = ST.meses[ST.mes];
  if (!d) return semArquivo();
  const ix = d.ix;
  const cols = colunasDoMes(d);
  // o plantel do mês é o do FECHAMENTO: linha tocada depois do dia 31 entra com
  // o valor do mês anterior (ver linhasEfetivas), senão a capa mostra um número
  // e o resumo contábil mostra outro
  const base = linhasEfetivas(ST.mes).slice();
  ST.ctx.plantel = {base, txtDe: txtPl, ordDe: ordPl, rotulos: Object.fromEntries(cols)};
  let linhas = aplicaFiltros(base, 'plantel', txtPl);
  if (ST.ordem.plantel.col != null) {
    const i = ST.ordem.plantel.col, dir = ST.ordem.plantel.dir, rot = d.cab[i];
    linhas.sort((a, b) => EH_NUM(rot)
      ? (num(a[i]) - num(b[i])) * dir
      : String(a[i] == null ? '' : a[i]).localeCompare(String(b[i] == null ? '' : b[i]), 'pt-BR') * dir);
  }
  const somaEsc = escopo => linhas.reduce((s, l) => s + patr(l, escopo, ix), 0);
  const semZerar = foraSemZerar(ST.mes);
  const trDe = l => {
    const x = semZerar.get(chaveCom(l, ix));
    return x ? `<tr class="pl-erro" title="${esc(`${x.status} com ${txtSemZerar(x)}: o haras não zerou`)}">` : '<tr>';
  };
  return `
    <div class="resumo-linha">
      <span>${linhas.length} de ${d.linhas.length} linhas</span>
      ${!semZerar.size ? '' : `<span class="neg">fora do plantel sem zerar na planilha: <b>${semZerar.size}</b></span>`}
      <span>Carla: <b>${rs(somaEsc('hpg'))}</b></span>
      <span>Eduardo: <b>${rs(somaEsc('eduardo'))}</b></span>
      <span>Carla + Eduardo: <b>${rs(somaEsc('hpg') + somaEsc('eduardo'))}</b></span>
    </div>
    ${chipsFiltro('plantel')}
    <div class="rolagem clara"><table class="t t-plantel">
      <thead>
        <tr>${cols.map(([i, r]) => cabFiltro('plantel', i, r, EH_NUM(r), ST.ordem.plantel)).join('')}</tr>
      </thead>
      <tbody>${linhas.map(l => `${trDe(l)}${cols.map(([i, r]) => {
          const txt = fmtCel(l, i, r);
          // nome e valor em destaque, QTDE e valor zerado recuam (tabela clara, plantel.css)
          const k = i === ix.nome ? ' nome-pl' : i === ix.qtde ? ' qtde-pl'
            : i === ix.valor ? (num(l[i]) ? ' valor-pl' : ' valor-pl vz') : '';
          return `<td class="${EH_NUM(r) ? '' : 'l'} cort${k}" title="${esc(txt)}">${esc(txt)}</td>`;
        }).join('')}</tr>`).join('')}</tbody>
    </table></div>`;
}

/* o texto da célula é o mesmo que a lista de filtro oferece — se as duas
   strings divergirem, marcar um valor não acha linha nenhuma */
const txtPl = (l, i) => {
  const d = ST.meses[ST.mes];
  return (d ? fmtCel(l, i, d.cab[i]) : '') || '—';
};
const ordPl = (l, i) => {
  const d = ST.meses[ST.mes];
  return d && EH_NUM(d.cab[i]) ? num(l[i]) : String(l[i] == null ? '' : l[i]);
};

function fmtCel(l, i, rotulo){
  const v = l[i];
  if (v == null || v === '') return '';
  if (EH_DATA(rotulo)) return dataBR(v);
  if (EH_PCT(rotulo)) return pct(v);
  if (EH_MOEDA(rotulo)) return rs(num(v));
  if (/IDADE/.test(norm(rotulo))) return num(v).toFixed(1);
  /* espaço duplicado/no fim vira valor DIFERENTE na lista do filtro: 'DA PAO
     GRANDE' aparecia duas vezes (292 e 15), e marcar uma não pegava a outra.
     O arquivo do haras é digitado à mão; normalizar aqui junta as duas. */
  return String(v).replace(/\s+/g, ' ').trim();
}

/* ---------- aba Movimentações ---------- */
function painelMov(){
  const d = ST.meses[ST.mes];
  if (!d) return semArquivo();
  const sub = ST.sub;
  const menu = [['movimentacoes', 'Movimentações'], ['conciliacao', 'Conciliação'], ['checks', 'Checks']];
  const corpo = sub === 'conciliacao' ? subConciliacao() : sub === 'checks' ? subChecks() : subMovimentacoes();
  return `<div class="submenu">${menu.map(([id, t]) =>
      `<button type="button" data-sub="${id}" class="${sub === id ? 'on' : ''}">${t}</button>`).join('')}</div>
    ${corpo}`;
}

/* colunas da aba Movimentações: rótulo, como extrair e se é número (pra ordenar
   e filtrar por coluna, igual à planilha) */
const COLS_MOV = [
  ['Nome', m => m.nome, 0],
  ['Sufixo', m => m.sufixo, 0],
  ['Categoria', m => m.categoria, 0],
  ['Status', m => m.status, 0],
  ['Dono', m => ATRIB[m.dono] || '', 0],
  ['Cota', m => m.cota_atual, 1],
  ['Valor', m => m.valor_atual, 1],
  ['Valor inicial', m => m.patr_ant, 1],
  ['Compras', m => classeDe(m) === 'compra' ? m.delta : 0, 1],
  ['Embriões', m => classeDe(m) === 'embriao' ? m.delta : 0, 1],
  ['Venda', m => classeDe(m) === 'venda' ? m.delta : 0, 1],
  ['Morte/doação', m => ['morte', 'doacao'].includes(classeDe(m)) ? m.delta : 0, 1],
  ['Reavaliação', m => classeDe(m) === 'reavaliacao' ? m.delta : 0, 1],
  ['Valor final', m => m.patr_atual, 1],
];
const classeDe = m => {
  const d = ST.decisoes[`${ST.mes}|${m.chave}`];
  return d ? d.classe : m.sugestao;
};
// colunas que carregam movimento de patrimônio (ganham sinal e cor)
const COLS_DELTA = ['Compras', 'Embriões', 'Venda', 'Morte/doação', 'Reavaliação'];

/* o texto da célula é o mesmo que a lista de filtro oferece — se as duas
   strings divergirem, marcar um valor não acha linha nenhuma */
function txtMov(m, i){
  const [rot, pega, ehNum] = COLS_MOV[i];
  const v = pega(m);
  // mesma normalização de espaço do plantel (ver fmtCel)
  if (!ehNum) return String(v == null ? '' : v).replace(/\s+/g, ' ').trim() || '—';
  if (rot === 'Cota') return pct(v);
  if (COLS_DELTA.includes(rot)) return v ? rs(v) : '—';
  return rs(v);
}
const ordMov = (m, i) => COLS_MOV[i][2] ? num(COLS_MOV[i][1](m)) : String(COLS_MOV[i][1](m) || '');

/* ---------- a fila, em fichas ----------

   Era uma tabela de 16 colunas. Três problemas que a ficha resolve de uma vez:
   a descrição do que aconteceu — a única informação da linha que não se deduz de
   nenhuma outra coluna — ficava no fim da tabela, longe do botão de registro;
   o `<select>` de "foi outra coisa" destoava no meio de botões; e nada cabia na
   tela sem rolagem horizontal.

   Cada pendência vira um cartão que pede UMA confirmação. A fileira de oito
   botões saiu (Arthur, 21/09/2026): oito alvos do mesmo tamanho não são uma
   pergunta, são um teste de pontaria — e qualquer um deles gravava no clique,
   sem chance de rever. Agora é seleção + OK: a sugestão vem escolhida, trocar
   é mexer no `<select>`, e só o OK grava.

   O corpo da ficha (o que mudou, a conta, o log, os avisos) é o detalhamento
   que a Conciliação abre no clique da linha — por isso mora em detalheMov. */
function detalheMov(m, fin){
  const deltas = [];
  if (m.mudou_status) deltas.push(['status', `${esc(m.mudou_status[0])} → ${esc(m.mudou_status[1])}`]);
  if (m.cota_ant !== m.cota_atual) deltas.push(['cota', `${pct(m.cota_ant)} → ${pct(m.cota_atual)}`]);
  if (m.valor_ant !== m.valor_atual) deltas.push(['valor', `${rs(m.valor_ant)} → ${rs(m.valor_atual)}`]);
  if (m.mudou_local) deltas.push(['local', `${esc(m.mudou_local[0])} → ${esc(m.mudou_local[1])}`]);
  if (m.mudou_categoria) deltas.push(['nascimento', `${esc(m.mudou_categoria[0])} → ${esc(m.mudou_categoria[1])}`]);
  if (m.so_log && m.local_atual) deltas.push(['local', `${esc(m.local_atual)} (já estava na planilha anterior)`]);
  if (m.mudou_dono) deltas.push(['dono', `${ATRIB[m.mudou_dono[0]] || '—'} → ${ATRIB[m.mudou_dono[1]] || '—'}`]);
  if (m.renome) deltas.push(['nome', `${esc(m.renome.de)} → ${esc(m.renome.para)}`]);
  if (m.entrou) deltas.push(['entrada', 'entrou no plantel']);
  if (m.saiu) deltas.push(['saída', 'saiu do controle']);
  if (m.qtd_recep) deltas.push(['quantidade', `${m.qtd_recep[0] ?? '—'} → ${m.qtd_recep[1] ?? '—'} receptoras`]);

  // só a coluna de sócios mudou: o cancelamento não devolve cota a esta linha
  const canc = m.so_socios ? null : (m.log || []).map(x => cancelamento(x.ocorrencia)).find(c => c && c.tipo);
  const avisos = [];
  const graves = [];
  if (m.sem_zerar) graves.push(`${m.sem_zerar.status} com ${txtSemZerar(m.sem_zerar)} na planilha: o haras não zerou`);
  // receptoras: quantidade mudou e o valor do conjunto não — falta o valor da entrada/saída
  if (m.qtd_recep && Math.abs(m.delta) < 0.01) graves.push(`a quantidade de receptoras mudou e o valor `
    + `ficou em ${rs(m.valor_atual)}: o haras não atualizou o valor`);
  if (m.log_sem_efeito) graves.push(`a ocorrência fala em movimentação e a planilha não mudou cota nem valor `
    + `(${pct(m.cota_atual)} de ${rs(m.valor_atual)}): conferir se o haras esqueceu a cota`);
  if (canc) avisos.push(canc.revenda ? 'venda cancelada e revendido'
    : `${canc.tipo} cancelada (cota ${canc.sentido === 'volta' ? 'volta' : 'sai'})`);
  if (m.posterior) avisos.push(`${m.posterior.length} ocorrência(s) POSTERIOR(es) ao mês `
    + '— mantido o valor do mês anterior');

  /* Ficha sem ocorrência no mês ficava muda: o LEGADO DA PAO GRANDE de ago/26
     só mudou de local (FAZENDA PAO GRANDE -> ARRENDAMENTO CESAR FURTADO, Δ R$
     0,00) e o log do haras não tem nada dele em 2026 — a última ocorrência é de
     01/09/2025. Sem descrição, o card não dizia POR QUE estava na fila. A
     origem é sempre a comparação das duas planilhas; dizer isso, e dizer que o
     log do mês está calado, é o que falta pra decidir. */
  const origem = m.so_socios
    ? `só no log de ${rotMes(ST.mes)}: a ocorrência só altera a coluna de sócios — cota e valor iguais`
    : m.log_sem_efeito
    ? `só no log de ${rotMes(ST.mes)}: cota e valor iguais aos do mês anterior`
    : m.ja_entrou
    ? `entrada já contada antes: ${dataBR(m.ja_entrou.data)} · ${m.ja_entrou.ocorrencia} — `
      + `a planilha de ${rotMes(mesAnterior(ST.mes))} já tinha ${pct(m.cota_ant)} de ${rs(m.valor_ant)}`
    : m.entrou_vendido
    ? `entrou no plantel com cota 0 (vendido antes de entrar): sem efeito no patrimônio`
    : m.so_log && !m.linha
    ? `só no log de ${rotMes(ST.mes)}: a ocorrência não corresponde a nenhuma linha da planilha`
    : m.so_log && m.com_mov
    ? `ocorrência de ${rotMes(ST.mes)} fora das movimentações do animal: sem efeito no patrimônio`
    : m.so_log && !m.cota_atual
    ? `só no log de ${rotMes(ST.mes)}: animal com cota 0 — a ocorrência não mexe no patrimônio`
    : m.so_log
    ? `só no log de ${rotMes(ST.mes)}: a planilha do mês anterior já trazia a mudança`
    : !(m.log || []).length
    ? `${deltas.length ? deltas.map(([r]) => r).join(', ') : 'valor'} mudou entre as planilhas`
      + ` · sem ocorrência no log de ${rotMes(ST.mes)}`
    : '';
  const ev = m.ev_ant != null;

  return `<div class="ficha-meta">${[m.categoria, m.sufixo, ATRIB[m.dono]].filter(Boolean).map(esc).join(' · ')}</div>
    ${!deltas.length ? '' : `<dl class="ficha-mudou">${deltas.map(([r, v]) =>
      `<dt>${r}</dt><dd>${v}</dd>`).join('')}</dl>`}
    <!-- a conta do animal: de onde saiu, o que mexeu, onde parou. Patrimônio é
         cota × valor + comissão, por isso ele não é o "valor" da linha acima -->
    <!-- evento da corrente (eventosEmOrdem): a conta é a do evento, não a do mês -->
    <div class="ficha-conta">
      <span><i>${ev ? 'antes do evento' : 'valor inicial'}</i><b>${rs(ev ? m.ev_ant : m.patr_ant)}</b></span>
      <span class="seta-conta">→</span>
      <span><i>movimentação</i><b class="${clsN(m.delta)}">${rs(m.delta)}</b></span>
      <span class="seta-conta">→</span>
      <span><i>${ev ? 'depois do evento' : 'valor final'}</i><b>${rs(ev ? m.ev_fim : m.patr_atual)}</b></span>
      ${m.cota_atual ? `<span class="conta-obs">${ev ? 'fim do mês: ' : ''}${pct(m.cota_atual)} de ${rs(m.valor_atual)}${
        m.comissao && m.comissao.atual ? ` + comissão ${rs(m.comissao.atual)}` : ''}</span>` : ''}
      ${m.comissao ? `<span class="conta-obs">inclui ${rs(m.comissao.delta)} de comissão</span>` : ''}
    </div>
    ${(m.log || []).map(l => `<p class="ficha-log">${dataBR(l.data)} · ${esc(l.ocorrencia)}</p>`).join('')}
    ${!m.evento ? '' : `<p class="ficha-log sem-log">${esc(m.evento)}</p>`}
    ${!origem ? '' : `<p class="ficha-log sem-log">${esc(origem)}</p>`}
    ${graves.map(g => `<p class="ficha-aviso grave">⚠ ${esc(g)}</p>`).join('')}
    ${!fin ? '' : `<p class="ficha-aviso">financeiro: venda de ${isoBR(fin.emissao)} (${esc(fin.pessoas.join(', '))})
      cancelada em ${isoBR(fin.baixa)} → ${fin.esperado}${m.sug_fin ? ' — o log sozinho sugeria outra coisa' : ''}</p>`}
    ${avisos.map(a => `<p class="ficha-aviso">⚠ ${esc(a)}</p>`).join('')}`;
}

function fichaMov(m, fin){
  /* sem sugestão, o select abre em branco e o OK só grava depois da escolha —
     gravar o primeiro da lista por inércia seria pior que não gravar */
  const opcoes = `<option value=""${m.sugestao ? '' : ' selected'}>— escolha —</option>`
    + CLASSES_MOV.map(c => `<option value="${c}"${c === m.sugestao ? ' selected' : ''}>${c}${
        c === m.sugestao ? (m.sug_fin ? ' (financeiro)' : ' (sugerido)') : ''}</option>`).join('');
  return `<div class="ficha">
    <div class="ficha-topo">
      <div class="ficha-nome" title="${esc(m.nome)}">${esc(m.nome)}</div>
      <div class="ficha-delta ${clsN(m.delta)}">${rs(m.delta)}</div>
    </div>
    ${detalheMov(m, fin)}
    <div class="ficha-perg">${souEditor ? `
      <span class="ficha-perg-rot${m.sugestao ? '' : ' sem-palpite'}">${m.sugestao
        ? 'Confirma movimentação:' : 'Sem sugestão — classifique:'}</span>
      <select class="cls-sel" data-sel="${esc(m.chave)}">${opcoes}</select>
      <button type="button" class="cls-ok" data-ok="${esc(m.chave)}">OK</button>
      <button type="button" class="cls-rm" data-rm="${esc(m.chave)}"
        title="Tira da fila e do resumo — para movimentação que não aconteceu">remover</button>`
      : `<span class="ficha-perg-rot${m.sugestao ? '' : ' sem-palpite'}">${m.sugestao
        ? `Sugerido: <b>${esc(m.sugestao)}</b>` : 'Sem sugestão'}</span>`}
    </div>
  </div>`;
}

function subMovimentacoes(){
  const mv = movimentacaoDoMes(ST.mes);
  if (!mv) return semArquivo();
  if (!ST.meses[mesAnterior(ST.mes)]) {
    return `<div class="aviso">Importe também ${rotMes(mesAnterior(ST.mes))} para comparar os dois meses.</div>`;
  }
  /* Movimentações é a FILA do que falta decidir. Mês FECHADO não tem fila: o
     mês foi encerrado, não há o que perguntar, e mostrar as fichas com os
     botões "Foi isto?" convidava a uma ação que o banco recusaria. O mês
     encerrado se lê na Conciliação, que é onde ele fica inteiro à vista. */
  const todas = mv.movs.filter(m => m.no_escopo || m.dono);
  const fechado = mesFechado(ST.mes);
  if (fechado) {
    return `<div class="ok-vazio">${rotMes(ST.mes)} está fechado — não há fila.
      As ${todas.length} movimentações do mês estão na aba <b>Conciliação</b>.${
      souEditor ? ' Para mexer, use <b>Reabrir mês</b> no topo.' : ''}</div>`;
  }
  const base = todas.filter(m => !ST.decisoes[`${ST.mes}|${m.chave}`]);
  const cc = checaCancelamentos(ST.mes, mv);
  const finDe = new Map();
  if (cc) for (const l of cc.linhas) for (const m of l.movs) finDe.set(m.chave, l);
  ST.ctx.mov = {base, txtDe: txtMov, ordDe: ordMov,
                rotulos: Object.fromEntries(COLS_MOV.map(([rot], i) => [i, rot]))};
  let movs = aplicaFiltros(base, 'mov', txtMov);
  if (ST.ordem.mov.col === 'd') {
    movs = movs.slice().sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta));
  } else if (ST.ordem.mov.col != null) {
    const i = ST.ordem.mov.col, dir = ST.ordem.mov.dir, pega = COLS_MOV[i][1], ehNum = COLS_MOV[i][2];
    movs = movs.slice().sort((a, b) => ehNum
      ? (num(pega(a)) - num(pega(b))) * dir
      : String(pega(a) || '').localeCompare(String(pega(b) || ''), 'pt-BR') * dir);
  }
  const nReg = todas.filter(m => ST.decisoes[`${ST.mes}|${m.chave}`]).length;
  if (!base.length) {
    return `<div class="ok-vazio">Nada na fila: as ${todas.length} movimentações de
      ${rotMes(ST.mes)} já foram confirmadas. Elas estão na aba Conciliação.</div>`;
  }
  // as colunas de texto viram o filtro da fila; as de dinheiro não fazem sentido aqui
  const FILTRAVEIS = [0, 1, 2, 3, 4];
  return `
    <div class="resumo-linha">
      <span>${movs.length}${movs.length === base.length ? '' : ' de ' + base.length} na fila de ${rotMes(ST.mes)}</span>
      <span>registrados: <b>${nReg}</b> de ${todas.length}</span>
      <span>Δ patrimônio: <b class="${clsN(movs.reduce((s, m) => s + m.delta, 0))}">${
        rs(movs.reduce((s, m) => s + m.delta, 0))}</b></span>
    </div>
    <div class="barra-filtro">
      <span class="barra-rot">filtrar</span>
      ${FILTRAVEIS.map(i => `<button type="button" class="fbtn-rot${
        (ST.filtros.mov[i] || []).length ? ' on' : ''}" data-fb="mov:${i}">${FUNIL}${COLS_MOV[i][0]}</button>`).join('')}
      <span class="barra-rot">ordenar</span>
      <button type="button" class="fbtn-rot${ST.ordem.mov.col == null ? ' on' : ''}" data-ord="mov:">arquivo</button>
      <button type="button" class="fbtn-rot${ST.ordem.mov.col === 'd' ? ' on' : ''}" data-ord="mov:d">maior Δ</button>
      <button type="button" class="fbtn-rot${ST.ordem.mov.col === 0 ? ' on' : ''}" data-ord="mov:0">nome</button>
    </div>
    ${chipsFiltro('mov')}
    <div class="rolagem fichas">${movs.map(m => {
      /* venda cancelada que o financeiro data: a classe dele vem escolhida no
         lugar do palpite do log (ver checaCancelamentos) */
      const f = finDe.get(m.chave);
      return fichaMov(f && f.esperado !== m.sugestao ? {...m, sugestao: f.esperado, sug_fin: true} : m, f);
    }).join('')}</div>`;
}

function subConciliacao(){
  const mv = movimentacaoDoMes(ST.mes);
  if (!mv) return semArquivo();
  /* Saiu a fila 'animal novo sem dono definido': ela existia porque o mapa não
     cobria todo animal e alguém tinha de escolher entre Carla e Eduardo. Com o
     dono vindo do sufixo, não há o que escolher. */
  const semLog = mv.movs.filter(m => !m.log.length && Math.abs(m.delta) >= 1 && (m.no_escopo || m.dono));
  /* Saiu o "log sem efeito": desde 09/12/2026 toda ocorrência do mês vira
     movimentação na fila (ver o fim de movimentacaoDoMes), então não sobra
     ocorrência solta para listar à parte — ela entra aqui quando é registrada. */
  /* A divisão é essa — Movimentações é a FILA do que falta decidir; Conciliação
     é onde o mês fechado fica à vista: tudo que já foi registrado, mais os
     cruzamentos entre as duas fontes (movimento que o log não menciona,
     ocorrência do log sem efeito no patrimônio). */
  /* Mês fechado conta como resolvido por inteiro: ele foi encerrado fora desta
     tela (ou por ela), e listar só o que passou pelo botão diria que um mês
     fechado está vazio. Mês aberto lista o que já foi confirmado. */
  const registradas = mv.movs
    .filter(m => (m.no_escopo || m.dono) && !removida(ST.mes, m)
                 && (mesFechado(ST.mes) || ST.decisoes[`${ST.mes}|${m.chave}`]));
  /* a movimentação removida some do diff (a linha voltou a ser a do mês anterior),
     então a lista sai das decisões, com o que a planilha dizia de cada uma */
  const removidas = Object.entries(ST.decisoes)
    .filter(([k, d]) => d && d.classe === CLASSE_REMOVIDA && k.startsWith(ST.mes + '|'))
    .map(([k, d]) => ({...d, chave: k.slice(ST.mes.length + 1)}));
  /* trancado = sem escrita: mês fechado, ou quem só vê a aba — que lê a
     Conciliação como se o mês estivesse fechado (sem formulário, sem remover,
     sem trocar classe) */
  const trancado = mesFechado(ST.mes) || !souEditor;
  const manuais = manuaisDoMes(ST.mes);
  /* Uma lista só (Arthur, 09/12/2026). Eram cinco blocos, cada um num formato:
     registradas (tabela), lançamentos manuais, removidas, movimentação sem
     ocorrência no log e ocorrência do log sem efeito (cartões). Agora cada coisa
     é uma linha — animal, classificação, Δ, quem registrou —, a origem vira
     etiqueta ao lado da classificação e o clique na linha abre o detalhamento
     (o mesmo corpo da ficha da fila, com o log e a conta do animal). */
  const cc = checaCancelamentos(ST.mes, mv);
  const finDe = new Map();
  if (cc) for (const l of cc.linhas) for (const m of l.movs) finDe.set(m.chave, l);
  const semLogK = new Set(semLog.map(m => m.chave));
  const regK = new Set(registradas.map(m => m.chave));
  const tag = (t, cls) => `<span class="tag${cls ? ' ' + cls : ''}">${t}</span>`;
  const linhas = [
    ...registradas.map(m => {
      // sem decisão (mês fechado sem registro na tela) vale a classe apurada
      const d = ST.decisoes[`${ST.mes}|${m.chave}`] || {classe: m.sugestao, autor: 'apurado'};
      return {k: 'mov:' + m.chave, nome: m.nome, delta: m.delta, autor: d.autor, conta: true,
        cls: (trancado ? `<span class="reg-ok">✓ ${esc(d.classe)}</span>`
          : `<select data-reg="${esc(m.chave)}">${CLASSES_MOV.map(c =>
              `<option value="${c}"${d.classe === c ? ' selected' : ''}>${c}</option>`).join('')}</select>`)
          + (semLogK.has(m.chave) ? tag('sem log') : ''),
        det: detalheMov(m, finDe.get(m.chave))};
    }),
    ...manuais.map(x => ({k: 'man:' + x.chave, nome: x.nome, delta: x.valor, autor: x.autor, conta: true,
      cls: `<span class="reg-ok">✓ ${esc(x.classe)}</span>${tag('manual')}`,
      det: `<p class="ficha-log">lançamento manual${x.nota ? ` · ${esc(x.nota)}` : ''}</p>${trancado ? ''
        : `<div class="conc-acoes"><button type="button" data-rmman="${esc(x.chave)}">remover</button></div>`}`})),
    // ainda na fila (aba Movimentações): aparece aqui porque o log do haras não fala dele
    ...semLog.filter(m => !regK.has(m.chave) && !removida(ST.mes, m)).map(m => ({
      k: 'mov:' + m.chave, nome: m.nome, delta: m.delta,
      cls: tag('na fila', 'alerta') + tag('sem log'), det: detalheMov(m, finDe.get(m.chave))})),
    ...removidas.map(x => ({k: 'rem:' + x.chave, nome: x.nome || x.chave.split('|')[0], autor: x.autor,
      cls: tag('removida', 'ruim'),
      det: `<p class="ficha-log">${esc(oQueAPlanilhaDizia(ST.mes, x.chave.split('#')[0]))}</p>${
        x.nota ? `<p class="ficha-log">motivo: ${esc(x.nota)}</p>` : ''}${trancado ? ''
        : `<div class="conc-acoes"><button type="button" data-restaura="${esc(x.chave)}">restaurar</button></div>`}`})),
  ];
  const totReg = linhas.filter(r => r.conta).reduce((s, r) => s + r.delta, 0);
  return `
    ${!souEditor ? '' : `<div class="barra-mes">
      <span class="nota-acao">${trancado
        ? `${rotMes(ST.mes)} está fechado. Reabrir (no topo) mantém tudo que já foi classificado.`
        : `${rotMes(ST.mes)} está aberto. Fechar (no topo) trava o registro; dá pra reabrir depois.`}</span>
    </div>`}
    ${trancado ? '' : `
      <h3>Lançar movimentação à mão</h3>
      <div class="item form-manual">
        <input id="mNome" placeholder="Nome do animal" class="cresce">
        <select id="mClasse">${CLASSES_MOV.map(c => `<option value="${c}">${c}</option>`).join('')}</select>
        <input id="mValor" placeholder="Valor (R$)" inputmode="decimal">
        <input id="mNota" placeholder="Observação (opcional)" class="cresce">
        <button type="button" class="botao-acao primario" id="mAdd">Lançar</button>
      </div>`}
    ${!linhas.length ? '' : `
      <h3>Movimentações de ${rotMes(ST.mes)} <span class="cont">${linhas.length}</span>${
        trancado || !registradas.length ? '' : `<button type="button" class="h3-acao" data-reiniciar="${ST.mes}"
          title="apaga todas as classificações deste mês">limpar classificações</button>`}</h3>
      <div class="rolagem inteira"><table class="t t-conc">
        <thead><tr><th class="l">Animal</th><th class="l">Classificação</th><th>Δ patrimônio</th>
          <th class="l">Quem registrou</th></tr></thead>
        <tbody>${linhas.map(r => {
          const k = `${ST.mes}|${r.k}`, ab = ST.concAbertos.has(k);
          return `<tr class="conc${ab ? ' open' : ''}" data-conc="${esc(k)}">
              <td class="l nome-conc" title="${esc(r.nome)}"><span class="chev">▸</span>${esc(r.nome)}</td>
              <td class="l">${r.cls}</td>
              <td class="${r.delta == null ? '' : clsN(r.delta)}">${r.delta == null ? '' : rs(r.delta)}</td>
              <td class="l">${esc(r.autor || '')}</td></tr>
            <tr class="conc-det"${ab ? '' : ' hidden'}><td colspan="4">${r.det}</td></tr>`;
        }).join('')}
        <tr class="tot"><td>total registrado</td><td></td>
          <td class="${clsN(totReg)}">${rs(totReg)}</td><td></td></tr>
        </tbody></table></div>`}
`;
}

/* O que a planilha do haras mostrava para o animal da movimentação removida, contra
   a linha que ficou valendo (a do mês anterior). */
function oQueAPlanilhaDizia(mes, k){
  const d = ST.meses[mes], ant = ST.meses[mesAnterior(mes)];
  if (!d || !ant) return '';
  const noArquivo = d.linhas.find(l => chaveCom(l, d.ix) === k);
  const mantida = paresEfetivos(mesAnterior(mes)).find(par => chaveCom(par.l, par.ix) === k);
  if (!noArquivo) return 'a planilha tirou o animal; fica a linha do mês anterior';
  if (!mantida) return 'a planilha incluiu o animal; ele não entra no mês';
  const partes = [];
  const q0 = num(mantida.l[mantida.ix.cota]), q1 = num(noArquivo[d.ix.cota]);
  const v0 = num(mantida.l[mantida.ix.valor]), v1 = num(noArquivo[d.ix.valor]);
  if (q0 !== q1) partes.push(`cota ${pct(q0)} → ${pct(q1)}`);
  if (v0 !== v1) partes.push(`valor ${rs(v0)} → ${rs(v1)}`);
  const st0 = norm(mantida.l[mantida.ix.status]), st1 = norm(noArquivo[d.ix.status]);
  if (st0 !== st1) partes.push(`status ${st0} → ${st1}`);
  return partes.length ? `na planilha: ${partes.join(' · ')} — mantido o mês anterior`
                       : 'mantida a linha do mês anterior';
}

function subChecks(){
  const d = ST.meses[ST.mes], ant = ST.meses[mesAnterior(ST.mes)];
  if (!d) return semArquivo();
  const mv = movimentacaoDoMes(ST.mes);
  const movs = mv ? mv.movs : [];

  /* Plantel Luxor é o que ESTAMOS calculando: as linhas efetivas do mês, já sem
     o que o haras editou depois do dia 31. Plantel Haras é o arquivo como veio.
     Os três primeiros checks comparam os dois lado a lado, e divergir neles quer
     dizer exatamente uma coisa: existe ocorrência datada fora do mês segurando
     alguma linha na versão anterior. */
  const somaEfetiva = campo =>
    linhasEfetivasIx(ST.mes).reduce((s, par) => s + (campo === 'comissao'
      ? comissaoDaLinha(par.l, par.ix) : num(par.l[par.ix[campo]])), 0);
  const somaArquivo = campo =>
    (d.linhas || []).reduce((s, l) => s + num(l[d.ix[campo]]), 0);

  /* O 4º check é só do Plantel Luxor, e é o fechamento em si: o patrimônio da
     Carla no plantel (cota × valor + comissão, sufixos DA PAO GRANDE e OUTRO)
     tem de ser o mesmo que o mês anterior mais as movimentações do mês. Os dois
     lados são nossos — por isso a coluna do haras aqui repete o fechamento, e
     não um número do arquivo. */
  const iniC = patrMes(mesAnterior(ST.mes), 'hpg'), fimC = patrMes(ST.mes, 'hpg');
  const movC = movs.reduce((s, m) => s + (m.delta_carla || 0), 0);
  // o check do fluxo é na régua do fluxo: cota × valor, como a Controladoria faz
  const iniProp = patrMesProp(mesAnterior(ST.mes), 'hpg'), fimProp = patrMesProp(ST.mes, 'hpg');

  /* Movimentação removida faz o plantel Luxor divergir do arquivo DE PROPÓSITO (a
     linha do mês anterior fica no lugar da planilha). Esse efeito é descontado dos
     três checks e mostrado em linha própria, para a divergência ter nome. */
  const rem = chavesRemovidas(ST.mes);
  const efeitoRem = campo => {
    if (!rem.size) return 0;
    const val = (l, ixl) => campo === 'comissao' ? comissaoDaLinha(l, ixl) : num(l[ixl[campo]]);
    const ef = linhasEfetivasIx(ST.mes).filter(par => rem.has(chaveCom(par.l, par.ix)))
      .reduce((s, par) => s + val(par.l, par.ix), 0);
    const arq = (d.linhas || []).filter(l => rem.has(chaveCom(l, d.ix))).reduce((s, l) => s + val(l, d.ix), 0);
    return ef - arq;
  };
  /* Cota zerada pelo log (ver linhasDoArquivo) é a outra divergência escolhida */
  const corrigidas = linhasEfetivasIx(ST.mes).filter(par => par.l._orig && !rem.has(chaveCom(par.l, par.ix)));
  const efeitoCorr = campo => corrigidas.reduce((s, par) => s + (campo === 'comissao'
    ? comissaoDaLinha(par.l, par.ix) - comissaoDaLinha(par.l._orig, par.ix)
    : num(par.l[par.ix[campo]]) - num(par.l._orig[par.ix[campo]])), 0);
  const efeito = campo => efeitoRem(campo) + efeitoCorr(campo);
  const linhas = [
    ['Valor: soma do plantel Luxor = soma do plantel do haras',
     somaEfetiva('valor') - efeito('valor'), somaArquivo('valor')],
    ['Comissões: soma do plantel Luxor = soma do plantel do haras',
     somaEfetiva('comissao') - efeito('comissao'), somaArquivo('comissao')],
    ['Cotas (%): soma do plantel Luxor = soma do plantel do haras',
     somaEfetiva('cota') - efeito('cota'), somaArquivo('cota'), 'cota'],
  ];
  if (rem.size) linhas.push(
    [`Movimentações removidas (${rem.size}): valor mantido do mês anterior × planilha`,
     somaArquivo('valor') + efeitoRem('valor'), somaArquivo('valor'), 'info']);
  if (corrigidas.length) linhas.push(
    [`Saída sem cota zerada na planilha (${corrigidas.length}): ${corrigidas.map(par =>
        esc(par.l[par.ix.nome])).join(', ')}`,
     somaArquivo('cota') + efeitoCorr('cota'), somaArquivo('cota'), 'info-cota']);
  // sem o mês anterior carregado não há 'inicial': o check acusaria diferença
  // que é só ausência de base
  /* Desde COMISSAO_DESDE a comissão está nas movimentações (pedido do Arthur,
     18/12/2026), então o check passa para a régua do saldo do resumo: cota × valor
     + comissão. Antes disso fica na régua sem comissão, que é a dos meses fechados. */
  const comComissao = ST.mes >= COMISSAO_DESDE;
  if (ant) linhas.push(comComissao
    ? ['Plantel da Carla (cota × valor + comissão) = inicial + movimentações do mês', fimC, iniC + movC]
    : ['Plantel da Carla (cota × valor) = inicial + movimentações do mês', fimProp, iniProp + movC]);

  /* Confronto com o resumo: o que as movimentações do mês somam tem de ser o que
     o Resumo Contábil publica no mês. Divergir quer dizer que dinheiro caiu numa
     causa sem linha no resumo (renome, sem efeito) ou ficou sem classificar — o
     saldo muda e nenhuma linha explica por quê. */
  const causasDoResumo = new Set(LINHAS_RESUMO.flatMap(([, cs]) => cs || []));
  const movEmCausa = movs.reduce((s, m) => {
    const dec = ST.decisoes[`${ST.mes}|${m.chave}`];
    return s + (causasDoResumo.has(dec ? dec.classe : m.sugestao) ? (m.delta_carla || 0) : 0);
  }, 0);
  const manuais = manuaisDoMes(ST.mes);
  const somaManuais = manuais.reduce((s, x) => s + x.valor, 0);
  linhas.push(['Confronto com o Resumo Contábil (Carla)', movEmCausa + somaManuais, movC + somaManuais]);
  /* Lançamento manual é, por definição, o que o diff dos arquivos NÃO viu — ele
     entra no resumo contábil e não no apurado. Fica como linha própria pra que
     essa diferença tenha nome, em vez de virar um check vermelho sem explicação. */
  if (manuais.length) linhas.push(
    [`Lançamentos manuais (${manuais.length}) — fora do apurado`, somaManuais, 0]);

  /* Confronto com o que foi divulgado. Vem junto com o mês (aba Resumo Contabil
     do mapa) porque é o número que valeu, e não se reproduz de trás pra frente. */
  const lib = d.liberado;
  if (lib) {
    if (lib.saldo_fim != null) linhas.push(['Saldo final = Resumo Contábil divulgado', fimC, lib.saldo_fim, 'divulgado']);
    if (lib.saldo_ini != null) linhas.push(['Saldo inicial = Resumo Contábil divulgado', iniC, lib.saldo_ini, 'divulgado']);
  }
  const regs = (mv ? mv.movs : []).filter(m => (m.no_escopo || m.dono) && m.delta);
  // fora do plantel e não zerado: erro da planilha, pede correção (ver foraSemZerar)
  const semZerar = [...foraSemZerar(ST.mes).values()];
  const linhaSemZerar = `<tr><td class="l">Vendido, óbito, doado e de terceiro com cota e valor zerados na planilha${!semZerar.length ? ''
      : ` — não zerados (${semZerar.length}): ${semZerar.map(x => `${esc(x.nome)} (${esc(txtSemZerar(x))})`).join(', ')}`}</td>
    <td></td><td>${semZerar.length}</td><td></td>
    <td class="l">${semZerar.length ? '<span class="tag ruim">haras não zerou</span>' : '<span class="tag ok">confere</span>'}</td></tr>`;
  // cancelamentos do financeiro × plantel (ver checaCancelamentos)
  const cc = checaCancelamentos(ST.mes, mv);
  const ruins = cc ? cc.linhas.filter(l => l.sit === 'diverge' || l.sit === 'sem_mov').length + cc.soPlantel.length : 0;
  const linhaCancel = `<tr><td class="l">Cancelamentos do financeiro × plantel</td>
    <td>${cc ? cc.linhas.filter(l => l.sit === 'confere').length : ''}</td><td>${cc ? cc.linhas.length : ''}</td><td></td>
    <td class="l">${ST.cancel[ST.mes] === undefined ? '<span class="tag">carregando</span>'
      : !cc ? '<span class="tag">sem arquivo</span>'
      : ruins ? '<span class="tag ruim">diverge</span>' : '<span class="tag ok">confere</span>'}</td></tr>`;
  const SIT = {confere: '<span class="tag ok">confere</span>', diverge: '<span class="tag ruim">diverge</span>',
               sem_mov: '<span class="tag ruim">sem movimentação no plantel</span>',
               cota0: '<span class="tag">cota 0 — só o recebível</span>'};
  const podeImportar = souEditor && !mesFechado(ST.mes);
  const blocoCancel = `
    <h3>Cancelamentos do financeiro${cc ? ` <span class="cont">${cc.linhas.length + cc.soPlantel.length}</span>` : ''}
      ${!podeImportar ? '' : `<label class="h3-acao">importar .xls (Haras e Eduardo)
        <input type="file" id="arqCanc" accept=".xls,.xlsx" multiple hidden></label>`}</h3>
    ${!cc ? '' : `${cc.arquivos.map(a => `<span class="tag">${esc(a)}</span>`).join(' ')}
    <div class="rolagem inteira"><table class="t t-check">
      <thead><tr><th class="l">Animal</th><th class="l">Lado</th><th class="l">Venda (emissão)</th>
        <th class="l">Cancelamento</th><th class="l">Comprador(es)</th><th class="l">Financeiro</th>
        <th class="l">Hub</th><th class="l">Situação</th></tr></thead>
      <tbody>${cc.linhas.map(l => `<tr><td class="l">${esc(l.animal)}</td><td class="l">${ATRIB[l.lado] || l.lado}</td>
          <td class="l">${isoBR(l.emissao)}</td><td class="l">${isoBR(l.baixa)}</td>
          <td class="l cort" title="${esc(l.pessoas.join(', '))}">${esc(l.pessoas.join(', '))}</td>
          <td class="l">${l.esperado}</td><td class="l">${esc(l.hub)}</td><td class="l">${SIT[l.sit]}</td></tr>`).join('')}
        ${cc.soPlantel.map(m => `<tr><td class="l">${esc(baseNome(m.nome))}</td><td class="l">${ATRIB[m.dono] || ''}</td>
          <td class="l">—</td><td class="l">—</td><td class="l">—</td><td class="l">—</td>
          <td class="l">${esc((ST.decisoes[`${ST.mes}|${m.chave}`] || {}).classe || m.sugestao || 'sem classe')}</td>
          <td class="l"><span class="tag ruim">sem título no financeiro</span></td></tr>`).join('')}
      </tbody></table></div>`}`;
  return `<div class="rolagem inteira"><table class="t t-check">
    <thead><tr><th class="l">Check de ${rotMes(ST.mes)}</th><th>Plantel Luxor</th><th>Plantel Haras</th><th>Diferença</th><th class="l">Situação</th></tr></thead>
    <tbody>${linhas.map(([t, a, b, un]) => {
      const dif = +(a - b).toFixed(4);
      /* Confere na VÍRGULA: os dois lados saem da mesma base e um centavo de
         diferença é diferença. A exceção é o confronto com o Resumo Contábil
         divulgado, que carrega arredondamento próprio da planilha
         (15.970.552,61 contra 15.970.552,71) — ali a régua segue sendo R$ 1,
         senão o check acusa erro que é da fonte. Em COTA, 0,0001 já é 0,01%. */
      const tol = un === 'cota' ? 0.0001 : un === 'divulgado' ? 1 : 0.005;
      const ok = Math.abs(dif) < tol;
      const f = un === 'cota' || un === 'info-cota' ? pct : rs;   // 'divulgado' também é dinheiro
      // linha informativa: a diferença é a que se escolheu ter
      if (un === 'info' || un === 'info-cota') return `<tr><td class="l">${t}</td><td>${f(a)}</td><td>${f(b)}</td>
        <td>${f(dif)}</td><td class="l"><span class="tag">${un === 'info' ? 'removidas' : 'cota zerada'}</span></td></tr>`;
      return `<tr><td class="l">${t}</td><td>${f(a)}</td><td>${f(b)}</td>
        <td class="${ok ? 'pos' : 'neg'}">${f(dif)}</td>
        <td class="l">${ok ? '<span class="tag ok">confere</span>' : '<span class="tag ruim">diverge</span>'}</td></tr>`;
    }).join('')}
    ${linhaSemZerar}
    ${linhaCancel}
    <tr><td class="l">Movimentações classificadas</td>
      <td>${regs.filter(m => ST.decisoes[`${ST.mes}|${m.chave}`] || m.sugestao).length}</td>
      <td>${regs.length}</td><td></td>
      <td class="l">${mesFechado(ST.mes) ? '<span class="tag">mês fechado</span>'
        : regs.every(m => ST.decisoes[`${ST.mes}|${m.chave}`] || m.sugestao) && regs.length
        ? '<span class="tag ok">mês completo</span>' : '<span class="tag ruim">falta classificar</span>'}</td></tr>
    </tbody></table></div>
    ${blocoCancel}`;
}

function painelResumo(){
  const r = resumoAno();
  const meses = Object.keys(r).sort();
  if (!meses.length) return `<div class="aviso">Importe pelo menos dois meses para o resumo contábil.</div>`;
  const val = (m, causas) => {
    if (!causas) return null;
    return causas.reduce((s, c) => s + (r[m].causas[c] || 0), 0);
  };
  /* Decomposição da linha (pedido do Arthur, 10/12/2026): o clique abre um animal
     por linha, com o valor dele em cada mês — a soma das sub-linhas é a célula.
     Morte e doação dividem a linha do resumo, então ali o animal leva a causa. */
  const NOME_CAUSA = {morte: 'morte', doacao: 'doação'};
  const subLinhas = causas => {
    const por = new Map();
    meses.forEach((m, i) => causas.forEach(c => (r[m].itens[c] || []).forEach(it => {
      const k = causas.length > 1 ? `${it.nome}|${c}` : it.nome;
      const g = por.get(k) || {nome: it.nome, causa: causas.length > 1 ? NOME_CAUSA[c] || c : '',
                               vals: meses.map(() => 0), oc: [], ord: i};
      g.vals[i] += it.valor;
      g.oc.push(...it.oc.map(o => `${rotMes(m)} · ${o}`));
      por.set(k, g);
    })));
    // na ordem dos meses e, no mesmo mês, do maior valor para o menor
    const gs = [...por.values()].sort((a, b) => a.ord - b.ord
      || Math.abs(b.vals[b.ord]) - Math.abs(a.vals[a.ord]) || a.nome.localeCompare(b.nome));
    return gs.map(g => {
      const soma = g.vals.reduce((a, b) => a + b, 0);
      return `<tr class="res-sub"><td title="${esc([g.nome, ...g.oc].join('\n'))}">${esc(g.nome)}${
        g.causa ? ` <span class="tag">${g.causa}</span>` : ''}</td>${
        g.vals.map(v => `<td class="${clsN(v)}">${Math.abs(v) >= 0.005 ? rs(v) : ''}</td>`).join('')}<td class="${clsN(soma)}">${rs(soma)}</td></tr>`;
    }).join('');
  };
  return `<div class="rolagem"><table class="t t-resumo">
    <thead><tr><th class="l">Título</th>${meses.map(m => `<th>${rotMes(m)}</th>`).join('')}<th>Ano</th></tr></thead>
    <tbody>${LINHAS_RESUMO.map(([rot, causas]) => {
      if (rot === 'Saldo inicial') return `<tr class="tot"><td>${rot}</td>${meses.map(m => `<td>${rs(r[m].ini)}</td>`).join('')}<td>${rs(r[meses[0]].ini)}</td></tr>`;
      if (rot === 'Saldo final') return `<tr class="tot"><td>${rot}</td>${meses.map(m => `<td>${rs(r[m].fim)}</td>`).join('')}<td>${rs(r[meses[meses.length - 1]].fim)}</td></tr>`;
      const vals = meses.map(m => val(m, causas));
      const soma = vals.reduce((a, b) => a + b, 0);
      const tem = meses.some(m => causas.some(c => (r[m].itens[c] || []).length));
      const aberta = tem && ST.resumoAbertos.has(rot);
      return `<tr${tem ? ` class="res-abre${aberta ? ' open' : ''}" data-resumo="${esc(rot)}" title="${
        aberta ? 'fechar' : 'abrir por animal'}"` : ''}><td><span class="chev">${tem ? '▸' : ''}</span>${rot}</td>${
        vals.map(v => `<td class="${clsN(v)}">${v ? rs(v) : '—'}</td>`).join('')}<td class="${clsN(soma)}">${rs(soma)}</td></tr>`
        + (aberta ? subLinhas(causas) : '');
    }).join('')}
    <tr><td>Movimentações classificadas</td>${meses.map(m => `<td>${
      r[m].classificado}/${r[m].total}${r[m].fechado ? ' ·&nbsp;fechado' : ''}</td>`).join('')}<td></td></tr>
    </tbody></table></div>`;
}


/* ================= exportar para Excel =================

   O arquivo é o FECHAMENTO do mês, não um retrato da tela: sai o mês inteiro,
   sem os filtros de coluna que estejam ligados. Quem exporta quer conferir ou
   entregar, e planilha com filtro escondido por baixo é a origem de metade dos
   erros de conferência.

   São três abas, nas mesmas contas que a tela mostra: o plantel do mês (já nas
   linhas efetivas, com a comissão herdada e o patrimônio por linha), as
   movimentações nas colunas do mapa da Controladoria e o Resumo Contábil do
   ano. */
const FMT_RS = '#,##0.00';
const FMT_PCT = '0.00%';

/* aoa_to_sheet não formata nada: sem isto o Excel mostra 15970552.71 cru. */
/* ---------- aba Visualização de dados: headcount de fim de mês ----------
   A série vem de `plantel.headcount.json` (tools/build_headcount_mensal.py, que
   roda no pedido do comitê): animais e receptoras por local no último dia de cada
   mês, pela mesma conta do slide de headcount do comitê e da semanal. Nada é
   recontado aqui — a regra de quem entra no headcount mora num lugar só.

   Em cada mês do eixo jan–dez, uma barra por ano marcado (o do topo e os anteriores),
   composta por local e por plantel/receptoras. Os meses que ainda não fecharam
   ficam no eixo, como "em aberto". As tabelas seguem o painel de gastos: o local abre plantel e
   receptoras, o mês abre os anos lado a lado. */
const HC_LOCAIS = {FAZENDA: 'Fazenda', ARRENDAMENTO: 'Arrendamento', CTE: 'CTE',
  CENTRAL: 'Central', SOCIO: 'Sócio'};
const HC_METRICAS = [['total', 'Plantel + receptoras'], ['animais', 'Plantel'], ['receptoras', 'Receptoras']];
const MES_CURTO = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez'];
const fmt1 = v => v == null || isNaN(v) ? '—' : v.toLocaleString('pt-BR', {minimumFractionDigits: 1, maximumFractionDigits: 1});
const fmt0 = v => v == null || isNaN(v) ? '—' : Math.round(v).toLocaleString('pt-BR');
const sinal = (v, casas) => v == null || isNaN(v) ? '—'
  : (v > 0 ? '+' : v < 0 ? '−' : '') + (casas ? fmt1(Math.abs(v)) : fmt0(Math.abs(v)));
const mesMin = i => MES_CURTO[i].toLowerCase();
const nomeLocal = k => k === 'TOTAL' ? 'Total' : (HC_LOCAIS[k] || k);

async function baixaHeadcount(){
  const c = sb();
  if (!c) return null;
  try {
    const { data, error } = await c.storage.from(balde()).createSignedUrl('plantel.headcount.json', 60);
    if (error || !data || !data.signedUrl) return null;
    const url = data.signedUrl + (data.signedUrl.includes('?') ? '&' : '?') + 'cb=' + Date.now();
    const res = await fetch(url, {cache: 'no-store'});
    return res.ok ? await res.json() : null;
  } catch (e) { return null; }
}

/* ECharts só entra quando a aba abre: são 1 MB que o Plantel não usa */
let _echartsP = null;
function garanteECharts(){
  if (window.echarts) return Promise.resolve();
  return _echartsP || (_echartsP = new Promise(ok => {
    const s = document.createElement('script');
    s.src = 'assets/vendor/echarts.min.js';
    s.onload = ok; s.onerror = ok;
    document.head.appendChild(s);
  }));
}

const chaveMes = (ano, i) => `${ano}-${String(i + 1).padStart(2, '0')}`;
const temMes = (a, i) => !!(ST.hc.meses || {})[chaveMes(a, i)];
const mediaDe = arr => {
  const v = arr.filter(x => x != null && !isNaN(x));
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
};
/* 'jan–out', 'fev–dez', 'mar' — o trecho do ano que a média cobre */
function trecho(idx){
  if (!idx.length) return '';
  return idx.length === 1 ? mesMin(idx[0]) : `${mesMin(idx[0])}–${mesMin(idx[idx.length - 1])}`;
}

function hcContexto(){
  const meses = Object.keys(ST.hc.meses || {}).sort();
  if (!meses.length) return null;
  const corte = ST.mes && ST.mes >= meses[0] ? ST.mes : meses[meses.length - 1];
  const ano = +corte.slice(0, 4);
  const anos = [...new Set(meses.map(m => +m.slice(0, 4)))].filter(a => a <= ano).sort();
  /* A série foi a jan/2022 (30/11/2026, plantel médio do comitê): cinco anos lado a
     lado não cabem no mês. Abre com os três mais recentes; os outros ficam nos botões
     de ano, desligados. Só na primeira vez — depois vale o que a pessoa marcou. */
  if (!ST.hcSel.anosPadrao) {
    anos.filter(a => a < ano - 2).forEach(a => ST.hcSel.anosOff.add(a));
    ST.hcSel.anosPadrao = true;
  }
  const anosVis = anos.filter(a => a === ano || !ST.hcSel.anosOff.has(a));
  const presentes = new Set(meses.filter(m => +m.slice(0, 4) <= ano)
    .flatMap(m => Object.keys(ST.hc.meses[m].locais || {})));
  const locais = [...Object.keys(HC_LOCAIS).filter(k => presentes.has(k)),
    ...[...presentes].filter(k => !(k in HC_LOCAIS)).sort()];
  const sel = locais.filter(k => ST.hcSel.locais.has(k));
  const met = HC_METRICAS.some(([k]) => k === ST.hcSel.met) ? ST.hcSel.met : 'total';
  // meses FECHADOS do ano, até o mês do topo; o resto do eixo é o ano em aberto
  const fechados = [];
  for (let i = 0; i < 12; i++) if (chaveMes(ano, i) <= corte && temMes(ano, i)) fechados.push(i);
  const ult = fechados.length ? fechados[fechados.length - 1] : -1;
  /* valor de um mês para uma lista de locais (vazia = todos); null = sem fechamento
     ou mês do ano corrente que ainda não fechou */
  /* local que não aparece em mês nenhum do ano (CTE antes de ago/25) é "não
     existia", não zero; dentro do ano, mês sem o local conta 0 */
  const noAno = {};
  const existeNoAno = (a, k) => (noAno[a] || (noAno[a] = new Set(Array.from({length: 12}, (_, i) =>
    Object.keys(((ST.hc.meses || {})[chaveMes(a, i)] || {}).locais || {})).flat()))).has(k);
  const valor = (a, i, locs, m) => {
    if (a === ano && !fechados.includes(i)) return null;
    const reg = (ST.hc.meses || {})[chaveMes(a, i)];
    if (!reg) return null;
    const ls = reg.locais || {};
    const ks = locs && locs.length ? locs.filter(k => existeNoAno(a, k)) : Object.keys(ls);
    if (!ks.length) return null;
    return ks.reduce((s, k) => {
      const v = ls[k] || {animais: 0, receptoras: 0};
      return s + (m === 'total' ? v.animais + v.receptoras : v[m]);
    }, 0);
  };
  const serie = (a, locs, m) => Array.from({length: 12}, (_, i) => valor(a, i, locs, m));
  // meses de `a` comparáveis com o ano do topo: os fechados que `a` também tem
  const comparaveis = a => fechados.filter(i => temMes(a, i));
  const doAno = a => a === ano ? fechados : Array.from({length: 12}, (_, i) => i).filter(i => temMes(a, i));
  return {ano, anos, anosVis, locais, sel, met, fechados, ult, valor, serie, comparaveis, doAno};
}

function painelDados(){
  if (ST.hc === undefined) return '<div class="aviso">Carregando o headcount…</div>';
  if (!ST.hc) return '<div class="aviso">Headcount mensal ainda não publicado.</div>';
  const c = hcContexto();
  ST.hcCtx = c;
  if (!c || !c.fechados.length) return `<div class="aviso">Nenhum fechamento de ${
    c ? c.ano : ''} no headcount até o mês escolhido.</div>`;
  const {ano, sel, met, fechados, ult} = c;
  const titLocais = sel.length ? sel.map(nomeLocal).join(' + ') : 'Todos os locais';
  const titMet = (HC_METRICAS.find(([k]) => k === met) || [])[1];

  const chipLocal = k => `<button type="button" class="chip-sel${ST.hcSel.locais.has(k) ? ' on' : ''}"`
    + ` data-hcloc="${k}">${esc(nomeLocal(k))}</button>`;
  const chipAno = a => {
    const on = a === ano || !ST.hcSel.anosOff.has(a);
    return `<button type="button" class="chip-sel chip-ano${on ? ' on' : ''}"${a === ano ? ' disabled' : ` data-hcano="${a}"`}`
      + ` style="--cor:${corAno(ano, a)}"><i></i>${a}</button>`;
  };

  // um cartão por ano visível: média do trecho comparável, e do ano inteiro
  const sAno = c.serie(ano, sel, met);
  const mAno = mediaDe(fechados.map(i => sAno[i]));
  const cartoes = c.anosVis.slice().reverse().map(a => {
    if (a === ano) {
      return `<div class="hc-kpi" style="--cor:${corAno(ano, a)}"><i>${a} · ${trecho(fechados)}</i><b>${fmt1(mAno)}</b>`
        + `<span>${MES_CURTO[ult]}/${String(a).slice(2)}: <strong>${fmt0(sAno[ult])}</strong></span></div>`;
    }
    const s = c.serie(a, sel, met), idx = c.comparaveis(a), todos = c.doAno(a);
    const mA = mediaDe(idx.map(i => s[i])), mCur = mediaDe(idx.map(i => sAno[i]));
    const d = mA == null || mCur == null ? null : mCur - mA;
    const pc = d == null || !mA ? '' : ` (${d > 0 ? '+' : ''}${Math.round(d / mA * 100)}%)`;
    return `<div class="hc-kpi" style="--cor:${corAno(ano, a)}"><i>${a} · ${trecho(idx)}</i><b>${fmt1(mA)}</b>`
      + `<span>${ano} vs ${a}: <strong>${sinal(d, 1)}${pc}</strong></span>`
      + `<span>${todos.length === 12 ? 'ano' : trecho(todos)}: ${fmt1(mediaDe(todos.map(i => s[i])))}</span></div>`;
  }).join('');

  return `
    <div class="hc">
      <div class="hc-ctrl">
        <span class="hc-ctrl-g"><span class="hc-ctrl-rot">Local</span>
          <button type="button" class="chip-sel${sel.length ? '' : ' on'}" data-hcloc="*">Todos</button>
          ${c.locais.map(chipLocal).join('')}</span>
        <span class="hc-ctrl-g"><span class="hc-ctrl-rot">Contagem</span><div class="seg">${HC_METRICAS.map(([k, rot]) =>
          `<button type="button" data-hcsel="met:${k}" class="${k === met ? 'on' : ''}">${rot}</button>`).join('')}</div></span>
        <span class="hc-ctrl-g"><span class="hc-ctrl-rot">Anos</span>${c.anos.slice().reverse().map(chipAno).join('')}</span>
        <span class="hc-ctrl-g"><span class="hc-ctrl-rot">Dividir por</span><div class="seg">${HC_COMPOR.map(([k, rot]) =>
          `<button type="button" data-hccomp="${k}" class="${k === ST.hcSel.compor ? 'on' : ''}">${rot}</button>`).join('')}</div></span>
      </div>
      <div class="hc-kpis">${cartoes}</div>
      <section class="hc-card">
        <div class="hc-card-cab"><h3>${esc(titLocais)} · ${esc(titMet)} no fim do mês</h3>${legendaHC(c)}</div>
        <div id="hcGraf" class="hc-graf"></div>
      </section>
      ${tabelaMediasHC(c)}
      ${tabelaMesesHC(c)}
    </div>`;
}

/* cabeçalho de seção recolhível: título + ações à direita */
function secaoHC(id, titulo, acoes, corpo){
  const fechada = ST.hcSecFechada.has(id);
  return `<section class="hc-sec${fechada ? ' fechada' : ''}">
    <div class="hc-sec-cab"><button type="button" class="hc-sec-tit" data-hcsec="${id}" aria-expanded="${!fechada}">`
    + `<span class="chev">${fechada ? '▸' : '▾'}</span>${titulo}</button>${fechada ? '' : `<span class="hc-sec-acoes">${acoes}</span>`}</div>
    ${fechada ? '' : corpo}</section>`;
}

/* linhas de um local: o total e, aberto, plantel e receptoras */
function linhasLocalHC(tab, c, k, celulas){
  const temRec = c.anosVis.some(a => c.doAno(a).some(i => c.valor(a, i, k === 'TOTAL' ? [] : [k], 'receptoras')));
  const chave = `${tab}:${k}`;
  const aberto = ST.hcAbertos.has(chave);
  const locs = k === 'TOTAL' ? [] : [k];
  const nome = `${temRec ? `<span class="chev">${aberto ? '▾' : '▸'}</span>` : '<span class="chev"></span>'}${esc(nomeLocal(k))}`;
  const cls = (k === 'TOTAL' ? 'hc-total' : 'hc-local') + (c.sel.includes(k) ? ' sel' : '') + (temRec ? ' abre' : '');
  let html = `<tr class="${cls}"${temRec ? ` data-hcrow="${chave}"` : ''}><td class="l">${nome}</td>${celulas(locs, 'total')}</tr>`;
  if (temRec && aberto) {
    html += `<tr class="hc-sub"><td class="l">Plantel</td>${celulas(locs, 'animais')}</tr>`
      + `<tr class="hc-sub"><td class="l">Receptoras</td>${celulas(locs, 'receptoras')}</tr>`;
  }
  return html;
}

/* Média por local: a média de cada ano (o do topo até o último fechamento), a do
   mesmo trecho em cada ano anterior e a diferença — só nos meses que os dois têm. */
function tabelaMediasHC(c){
  const {ano, anosVis} = c;
  const ant = anosVis.filter(a => a !== ano).reverse();
  const cab = anosVis.map(a => {
    const idx = c.doAno(a);
    return `<th class="th-ano" style="--cor:${corAno(ano, a)}">${a}${idx.length < 12 ? `<small>${trecho(idx)}</small>` : ''}</th>`;
  }).join('')
    + ant.map(a => `<th class="ini">${a}<small>${trecho(c.comparaveis(a))}</small></th>`).join('')
    + ant.map((a, j) => `<th class="${j ? '' : 'ini'}">${ano} vs ${a}</th>`).join('');
  const celulas = (locs, m) => {
    const med = (a, idx) => mediaDe(idx.map(i => c.valor(a, i, locs, m)));
    return anosVis.map(a => `<td>${fmt1(med(a, c.doAno(a)))}</td>`).join('')
      + ant.map(a => `<td class="ini">${fmt1(med(a, c.comparaveis(a)))}</td>`).join('')
      + ant.map((a, j) => {
        const idx = c.comparaveis(a), x = med(ano, idx), y = med(a, idx);
        return `<td class="hc-delta${j ? '' : ' ini'}">${sinal(x == null || y == null ? null : x - y, 1)}</td>`;
      }).join('');
  };
  const corpo = [...c.locais, 'TOTAL'].map(k => linhasLocalHC('med', c, k, celulas)).join('');
  const todos = [...c.locais, 'TOTAL'].every(k => ST.hcAbertos.has(`med:${k}`));
  return secaoHC('medias', 'Média por local',
    `<button type="button" class="hc-acao" data-hcbtn="locais:med">${todos ? 'Recolher locais' : 'Abrir plantel e receptoras'}</button>`,
    `<div class="rolagem clara hc-tab"><table class="t t-plantel">
      <thead><tr><th class="l">Local</th>${cab}</tr></thead><tbody>${corpo}</tbody></table></div>`);
}

/* Mês a mês: fechado, o mês mostra o ano do topo; aberto, todos os anos marcados e
   a diferença para cada anterior. A média segue a mesma ideia, no trecho comparável. */
function tabelaMesesHC(c){
  const {ano, anosVis, ult} = c;
  const ant = anosVis.filter(a => a !== ano).reverse();
  const asc = anosVis.slice().reverse();      // o ano do topo primeiro
  const nAb = asc.length + ant.length;
  const grupos = [...MES_CURTO.map((m, i) => ({k: String(i), rot: m, i})), {k: 'media', rot: 'Média', i: null}];
  const aberto = g => ST.hcMesAberto.has(g.k);
  const cab1 = grupos.map(g => {
    const em = g.i != null && g.i > ult;
    const cls = ['hc-mes', aberto(g) ? 'open' : '', em ? 'em-aberto' : '', g.k === 'media' ? 'ini' : ''].filter(Boolean).join(' ');
    return `<th class="${cls}" data-hcmes="${g.k}" ${aberto(g) ? `colspan="${nAb}"` : 'rowspan="2"'}`
      + ` title="${aberto(g) ? 'fechar' : 'abrir os anos de'} ${g.rot}">${g.rot}<span class="chev">${aberto(g) ? '▾' : '▸'}</span>`
      + `${g.k === 'media' ? `<small>${trecho(c.fechados)}</small>` : ''}</th>`;
  }).join('');
  const cab2 = grupos.filter(aberto).map(() =>
    asc.map((a, j) => `<th class="sub${j ? '' : ' ini'} th-ano" style="--cor:${corAno(ano, a)}">${String(a).slice(2)}</th>`).join('')
    + ant.map(a => `<th class="sub">vs ${String(a).slice(2)}</th>`).join('')).join('');
  const celulas = (locs, m) => grupos.map(g => {
    const em = g.i != null && g.i > ult;
    const v = a => g.k === 'media'
      ? mediaDe((a === ano ? c.fechados : c.comparaveis(a)).map(i => c.valor(a, i, locs, m)))
      : c.valor(a, g.i, locs, m);
    const fmt = g.k === 'media' ? fmt1 : fmt0;
    if (!aberto(g)) return `<td class="${[em ? 'em-aberto' : '', g.k === 'media' ? 'hc-media ini' : ''].join(' ')}">${em ? '' : fmt(v(ano))}</td>`;
    return asc.map((a, j) => `<td class="${[j ? '' : 'ini', a === ano && em ? 'em-aberto' : '', a === ano ? 'cur' : ''].join(' ')}">${
      a === ano && em ? '' : fmt(v(a))}</td>`).join('')
      + ant.map(a => {
        let x, y;
        if (g.k === 'media') {
          const idx = c.comparaveis(a);
          x = mediaDe(idx.map(i => c.valor(ano, i, locs, m))); y = mediaDe(idx.map(i => c.valor(a, i, locs, m)));
        } else { x = c.valor(ano, g.i, locs, m); y = c.valor(a, g.i, locs, m); }
        return `<td class="hc-delta${em ? ' em-aberto' : ''}">${x == null || y == null ? '' : sinal(x - y, g.k === 'media')}</td>`;
      }).join('');
  }).join('');
  const corpo = [...c.locais, 'TOTAL'].map(k => linhasLocalHC('mes', c, k, celulas)).join('');
  const todosMeses = grupos.every(aberto);
  const todosLocais = [...c.locais, 'TOTAL'].every(k => ST.hcAbertos.has(`mes:${k}`));
  return secaoHC('meses', 'Mês a mês',
    `<button type="button" class="hc-acao" data-hcbtn="meses">${todosMeses ? 'Recolher meses' : 'Abrir todos os meses'}</button>`
    + `<button type="button" class="hc-acao" data-hcbtn="locais:mes">${todosLocais ? 'Recolher locais' : 'Abrir plantel e receptoras'}</button>`,
    `<div class="rolagem clara hc-tab"><table class="t t-plantel hc-meses">
      <thead><tr><th class="l" rowspan="2">Local</th>${cab1}</tr><tr>${cab2}</tr></thead>
      <tbody>${corpo}</tbody></table></div>`);
}

/* Cor por ANO, contada a partir do ano do topo (0 = ele, 1 = o anterior...): ligar e
   desligar anos não repinta ninguém. Validada com dataviz/validate_palette.js sobre o
   fundo #E6ECF1, todas acima de 3:1.
   A composição da barra (local ou plantel/receptoras) é feita em TONS da cor do ano,
   do mais escuro (embaixo) ao mais claro: o ano continua sendo a cor, e a parte é a
   intensidade, igual em todos os anos. */
const HC_CORES = ['#A87D02', '#2459A8', '#00916E', '#A8458F'];
const corAno = (ano, a) => HC_CORES[ano - a] || '#7A8C9C';
const HC_COMPOR = [['local', 'Local'], ['contagem', 'Plantel e receptoras'], ['todos', 'Todos'], ['nada', 'Só o total']];
/* receptoras: hachuradas por cima do tom — no "Todos" o tom diz o local e a hachura diz
   que é receptora, sem precisar de mais cores */
const HC_HACHURA = {symbol: 'rect', symbolSize: 1, dashArrayX: [1, 0], dashArrayY: [2, 3],
  rotation: -Math.PI / 4, color: 'rgba(255,255,255,.6)'};
const HC_TONS = {local: [0, .34, .56, .72, .84], contagem: [0, .5]};
const HC_ORDEM_PILHA = ['FAZENDA', 'ARRENDAMENTO', 'SOCIO', 'CTE', 'CENTRAL'];
const BASE_LEGENDA = '#3E5468';
const partesDe = met => met === 'total' ? ['animais', 'receptoras'] : [met];
/* mistura com branco: t = 0 é a cor cheia, t = 1 é branco */
function tom(hex, t){
  const n = parseInt(hex.slice(1), 16);
  const ch = s => Math.round(((n >> s) & 255) + (255 - ((n >> s) & 255)) * t);
  return `rgb(${ch(16)},${ch(8)},${ch(0)})`;
}

function locaisDoGrafico(c){
  const base = c.sel.length ? c.sel : c.locais;
  return [...HC_ORDEM_PILHA.filter(k => base.includes(k)), ...base.filter(k => !HC_ORDEM_PILHA.includes(k))];
}

/* as partes de cada barra, de baixo pra cima, conforme "Dividir por": cada uma com o seu
   tom (t, mistura com branco) e se é hachurada (receptoras). "Todos" = cada local dividido
   em plantel e receptoras. */
function partesHC(c){
  const locs = locaisDoGrafico(c), modo = ST.hcSel.compor, pts = partesDe(c.met);
  const nomePt = pt => pt === 'animais' ? 'Plantel' : 'Receptoras';
  const tomLocal = j => HC_TONS.local[j] ?? .9;
  if (modo === 'todos' && locs.length > 1 && pts.length > 1) {
    return locs.flatMap((k, j) => pts.map(pt => ({id: `${k}|${pt}`, nome: `${nomeLocal(k)} · ${nomePt(pt)}`,
      local: k, t: tomLocal(j), hach: pt === 'receptoras', val: (a, i) => c.valor(a, i, [k], pt)})));
  }
  if ((modo === 'local' || modo === 'todos') && locs.length > 1) {
    return locs.map((k, j) => ({id: k, nome: nomeLocal(k), t: tomLocal(j), hach: false,
      val: (a, i) => c.valor(a, i, [k], c.met)}));
  }
  if (pts.length > 1 && (modo === 'contagem' || modo === 'todos' || (modo === 'local' && c.met === 'total'))) {
    return pts.map((pt, j) => ({id: pt, nome: nomePt(pt), t: HC_TONS.contagem[j], hach: pt === 'receptoras',
      val: (a, i) => c.valor(a, i, locs, pt)}));
  }
  return [{id: 'total', nome: 'Total', t: 0, hach: false, val: (a, i) => c.valor(a, i, locs, c.met)}];
}

function legendaHC(c){
  const partes = partesHC(c);
  const sw = (cor, hach) => `<i class="sw${hach ? ' hach' : ''}" style="--cor:${cor}"></i>`;
  const anos = c.anosVis.map(a => `<span>${sw(corAno(c.ano, a))}${a}</span>`).join('');
  let itens = [];
  if (partes.some(p => p.local)) {
    // "Todos": um item por local (o tom) e plantel × receptoras (liso × hachurado)
    const vistos = [];
    partes.forEach(p => { if (!vistos.some(v => v.local === p.local)) vistos.push(p); });
    itens = vistos.map(p => `<span>${sw(tom(BASE_LEGENDA, p.t))}${esc(nomeLocal(p.local))}</span>`);
    itens.push(`<span class="hc-leg-sep"><span>${sw(tom(BASE_LEGENDA, .34))}Plantel</span>`
      + `<span>${sw(tom(BASE_LEGENDA, .34), true)}Receptoras</span></span>`);
  } else if (partes.length > 1) {
    itens = partes.map(p => `<span>${sw(tom(BASE_LEGENDA, p.t), p.hach)}${esc(p.nome)}</span>`);
  }
  const escada = itens.length ? `<span class="hc-leg-sep">${itens.join('')}</span>` : '';
  return `<div class="hc-leg">${anos}${escada}</div>`;
}

function montaGraficoHC(){
  if (ST.hcChart) { ST.hcChart.dispose(); ST.hcChart = null; }
  const el = document.getElementById('hcGraf');
  const c = ST.hcCtx;
  if (!el || !window.echarts || !c || !c.fechados.length) return;
  const {ano, met, ult} = c;
  const anos = c.anosVis.slice();                    // do mais antigo ao do topo
  const locs = locaisDoGrafico(c);
  const partes = partesHC(c);
  const total = (a, i) => c.valor(a, i, locs, met);

  const series = [];
  anos.forEach(a => {
    const cor = corAno(ano, a);
    const doAno = partes.map((p, j) => ({p, j, dados: MES_CURTO.map((_, i) => p.val(a, i))}))
      .filter(x => x.dados.some(v => v));
    doAno.forEach((x, n) => series.push({
      name: `${a}|${x.p.id}`, type: 'bar', stack: String(a), data: x.dados,
      barGap: '14%', barCategoryGap: '30%', barMaxWidth: 30,
      itemStyle: {color: tom(cor, x.p.t), borderColor: '#E6ECF1', borderWidth: doAno.length > 1 ? 1 : 0,
        borderRadius: n === doAno.length - 1 ? [3, 3, 0, 0] : 0, ...(x.p.hach ? {decal: HC_HACHURA} : {})},
      emphasis: {disabled: true},
    }));
    // série vazia no topo da pilha só para escrever o total da barra
    series.push({
      name: `${a}|total`, type: 'bar', stack: String(a), barGap: '14%', barCategoryGap: '30%',
      data: MES_CURTO.map((_, i) => total(a, i) == null ? null : 0),
      itemStyle: {color: 'transparent'}, silent: true,
      label: {show: true, position: 'top', distance: 4, color: a === ano ? '#0B2236' : '#6B8296',
        fontSize: 10.5, fontWeight: a === ano ? 700 : 500, formatter: p => fmt0(total(a, p.dataIndex))},
    });
  });
  if (ult < 11 && series.length) series[0].markArea = {
    silent: true, itemStyle: {color: 'rgba(10,48,80,.05)'}, label: {show: false},
    data: [[{xAxis: MES_CURTO[ult + 1]}, {xAxis: MES_CURTO[11]}]],
  };

  const ch = echarts.init(el, null, {renderer: 'canvas'});
  ch.setOption({
    backgroundColor: 'transparent', animationDuration: 400,
    textStyle: {fontFamily: '"Segoe UI", system-ui, sans-serif', color: '#14304A'},
    grid: {left: 42, right: 8, top: 24, bottom: 40},
    legend: {show: false},
    tooltip: {
      trigger: 'axis', backgroundColor: '#FFFFFF', borderColor: '#AFC0CE', padding: [9, 12],
      textStyle: {color: '#14304A', fontSize: 12}, confine: true,
      axisPointer: {type: 'shadow', shadowStyle: {color: 'rgba(10,48,80,.05)'}},
      formatter: ps => {
        const i = ps[0].dataIndex;
        // "Todos": uma coluna por local, com plantel + receptoras na célula
        const grupos = [];
        partes.forEach(p => {
          const k = p.local || p.id;
          let g = grupos.find(x => x.k === k);
          if (!g) grupos.push(g = {k, nome: p.local ? nomeLocal(p.local) : p.nome, ps: []});
          g.ps.push(p);
        });
        const th = t => `<th style="text-align:right;padding-left:14px;font-weight:600;color:#4A6378">${esc(t)}</th>`;
        const cab = partes.length < 2 ? '' : grupos.map(g => th(g.nome)).join('');
        const celula = (g, a) => g.ps.map((p, n) => n ? `<span style="color:#6B8296"> + ${fmt0(p.val(a, i))}</span>`
          : fmt0(p.val(a, i))).join('');
        const linhas = anos.slice().reverse().map(a => {
          const t = total(a, i);
          if (t == null) return '';
          const cel = partes.length < 2 ? '' : grupos.map(g =>
            `<td style="text-align:right;padding-left:14px;white-space:nowrap">${celula(g, a)}</td>`).join('');
          return `<tr><td style="white-space:nowrap"><span style="display:inline-block;width:9px;height:9px;`
            + `border-radius:2px;background:${corAno(ano, a)};margin-right:6px"></span>`
            + `<b style="font-weight:${a === ano ? 700 : 600}">${a}</b></td>`
            + `<td style="text-align:right;padding-left:14px;font-weight:700">${fmt0(t)}</td>${cel}</tr>`;
        }).join('');
        const st = (i > ult ? ` <span style="color:#6B8296">· ${ano} em aberto</span>` : '')
          + (partes.some(p => p.local) ? ` <span style="color:#6B8296">· plantel + receptoras</span>` : '');
        return `<b>${MES_CURTO[i]}</b>${st}<table style="margin-top:5px;border-collapse:collapse">`
          + `<tr><th></th><th style="text-align:right;padding-left:14px;color:#4A6378;font-weight:600">Total</th>${cab}</tr>`
          + `${linhas}</table>`;
      },
    },
    // o "em aberto" vai embaixo do mês, no eixo: em cima ele brigava com os totais
    xAxis: {type: 'category', data: MES_CURTO, axisTick: {show: false},
      axisLine: {lineStyle: {color: '#AFC0CE'}},
      axisLabel: {color: '#14304A', fontSize: 12, fontWeight: 600, lineHeight: 14, interval: 0,
        formatter: (m, i) => i > ult ? `{ab|${m}}\n{s|em aberto}` : m,
        rich: {ab: {color: '#6B8296', fontSize: 12, fontWeight: 600}, s: {color: '#6B8296', fontSize: 10}}}},
    yAxis: {type: 'value', min: 0, splitNumber: 4, axisLabel: {color: '#6B8296', fontSize: 11},
      splitLine: {lineStyle: {color: '#D5DEE6'}}},
    series,
  });
  ST.hcChart = ch;
}

window.addEventListener('resize', () => { if (ST.hcChart) ST.hcChart.resize(); });

function formataCols(ws, aoa, formatos){
  for (const [col, z] of Object.entries(formatos)) {
    for (let r = 1; r < aoa.length; r++) {
      const cel = ws[XLSX.utils.encode_cell({r, c: +col})];
      if (cel && cel.t === 'n') cel.z = z;
    }
  }
  ws['!cols'] = aoa[0].map((h, i) => ({wch: Math.min(46, Math.max(10,
    aoa.reduce((w, l) => Math.max(w, String(l[i] == null ? '' : l[i]).length), 0) + 2))}));
}
function poeAba(wb, nome, aoa, formatos){
  const ws = XLSX.utils.aoa_to_sheet(aoa);
  formataCols(ws, aoa, formatos || {});
  XLSX.utils.book_append_sheet(wb, ws, nome);
}

function abaPlantelXls(){
  const d = ST.meses[ST.mes];
  const cols = colunasDoMes(d);
  const cab = [...cols.map(([, r]) => r), 'Dono', 'Patrimônio'];
  const fmt = {};
  /* cota é fração no arquivo (0,5) — como dinheiro sairia "0,50" e como
     percentual sai "50,00%", que é o que a planilha do haras mostra */
  cols.forEach(([i], j) => {
    if (!EH_NUM(d.cab[i])) return;
    fmt[j] = /COTA|PLANTEL HPG|PLANTEL EDUARDO/.test(norm(d.cab[i])) ? FMT_PCT : FMT_RS;
  });
  fmt[cols.length + 1] = FMT_RS;
  /* A coluna COMISSÃO (R$) sai com a comissão EFETIVA, a mesma que o patrimônio
     usa — não uma segunda coluna ao lado. Nos meses em que o haras ainda não
     lançou, é aqui que a herança aparece, no lugar onde ela é lida. */
  const linhas = linhasEfetivasIx(ST.mes).map(par => [
    ...cols.map(([i]) => {
      if (i === par.ix.comissao) return comissaoDaLinha(par.l, par.ix);
      const v = par.l[i];
      return v instanceof Date ? v : (v == null ? '' : v);
    }),
    ATRIB[donoDaLinha(par.l, par.ix)] || '',
    num(par.l[par.ix.cota]) * num(par.l[par.ix.valor]) + comissaoDaLinha(par.l, par.ix),
  ]);
  return [[cab, ...linhas], fmt];
}

function abaMovsXls(){
  const mv = movimentacaoDoMes(ST.mes);
  const cab = [...COLS_MOV.map(([r]) => r), 'Classe', 'Δ Carla', 'Origem', 'Ocorrência'];
  const fmt = {};
  COLS_MOV.forEach(([rot, , ehNum], i) => { if (ehNum) fmt[i] = rot === 'Cota' ? FMT_PCT : FMT_RS; });
  fmt[COLS_MOV.length + 1] = FMT_RS;                 // Δ Carla
  const linhas = (mv ? mv.movs : []).filter(m => !removida(ST.mes, m)).map(m => [
    ...COLS_MOV.map(([, pega]) => pega(m)),
    classeDe(m) || '(sem classe)', m.delta_carla, 'apurado',
    (m.log || []).map(l => l.ocorrencia).join(' / '),
  ]);
  /* Lançamento manual não sai do diff dos arquivos, então não está em `movs` —
     sem ele a aba não soma o mesmo que o Resumo Contábil. */
  const iFinal = COLS_MOV.findIndex(([r]) => r === 'Valor final');
  for (const x of manuaisDoMes(ST.mes)) {
    const l = new Array(COLS_MOV.length).fill('');
    l[0] = x.nome;
    if (iFinal >= 0) l[iFinal] = x.valor;
    linhas.push([...l, x.classe, x.valor, 'manual', x.nota || '']);
  }
  return [[cab, ...linhas], fmt];
}

function abaResumoXls(){
  const r = resumoAno();
  const meses = Object.keys(r).sort();
  const cab = ['Título', ...meses.map(rotMes), 'Ano'];
  const val = (m, causas) => causas ? causas.reduce((s, c) => s + (r[m].causas[c] || 0), 0) : 0;
  const linhas = LINHAS_RESUMO.map(([rot, causas]) => {
    if (rot === 'Saldo inicial') return [rot, ...meses.map(m => r[m].ini), r[meses[0]].ini];
    if (rot === 'Saldo final') return [rot, ...meses.map(m => r[m].fim), r[meses[meses.length - 1]].fim];
    const vs = meses.map(m => val(m, causas));
    return [rot, ...vs, vs.reduce((a, b) => a + b, 0)];
  });
  linhas.push(['Movimentações classificadas',
    ...meses.map(m => `${r[m].classificado}/${r[m].total}`), '']);
  const aoa = [cab, ...linhas];
  const fmt = {};
  for (let c = 1; c < cab.length; c++) fmt[c] = FMT_RS;
  return [aoa, fmt];
}

function exportaExcel(){
  if (!ST.meses[ST.mes]) { alert('Importe o arquivo do mês antes de exportar.'); return; }
  const wb = XLSX.utils.book_new();
  for (const [nome, monta] of [['Plantel', abaPlantelXls], ['Movimentações', abaMovsXls],
                               ['Resumo contábil', abaResumoXls]]) {
    const [aoa, fmt] = monta();
    poeAba(wb, nome, aoa, fmt);
  }
  const buf = XLSX.write(wb, {bookType: 'xlsx', type: 'array'});
  const url = URL.createObjectURL(new Blob([buf],
    {type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}));
  const a = document.createElement('a');
  a.href = url;
  a.download = `Plantel HPG - ${rotMes(ST.mes).replace('/', '-')}.xlsx`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

const semArquivo = () => !souEditor ? '<div class="aviso">Nenhum arquivo importado.</div>'
  : `<div class="aviso">Nenhum arquivo importado. Use <b>Importar arquivo</b> e escolha o
  plantel enviado pelo haras (ou o mapa de movimentação, que traz a atribuição Carla/Eduardo).</div>`;

/* ---------- casca ---------- */
const ABAS = [['plantel', 'Plantel'], ['mov', 'Movimentações'], ['resumo', 'Resumo contábil'],
  ['dados', 'Visualização de dados']];

function pinta(){
  document.getElementById('abas').innerHTML = ABAS.map(([id, t]) =>
    `<button type="button" data-aba="${id}" class="${ST.aba === id ? 'on' : ''}">${t}</button>`).join('');
  const el = document.getElementById('painel');
  if (ST.hcChart) { ST.hcChart.dispose(); ST.hcChart = null; }
  el.innerHTML = ST.aba === 'plantel' ? painelPlantel() : ST.aba === 'mov' ? painelMov()
    : ST.aba === 'dados' ? painelDados() : painelResumo();
  if (ST.aba === 'dados') montaGraficoHC();
  posPop();
}

function liga(){
  document.body.addEventListener('click', async e => {
    const aba = e.target.closest('[data-aba]');
    if (aba) {
      ST.aba = aba.dataset.aba; ST.pop = null; pintaPop();
      /* O resumo é YTD: precisa de TODOS os meses. Pintar antes de carregar
         mostrava um resumo com um mês só — o único que estava na memória —, que
         se corrigia sozinho no clique seguinte e parecia filtro quebrado. Agora
         avisa que está carregando e só desenha com o ano inteiro na mão. */
      const ateAqui = ST.disponiveis.filter(m => m <= ST.mes);
      if (ST.aba === 'resumo' && ateAqui.some(m => !ST.meses[m])) {
        document.getElementById('painel').innerHTML =
          '<div class="aviso">Carregando os meses do ano para o resumo…</div>';
        await garanteMeses(ateAqui);
      }
      // a série do headcount é um arquivo só, baixado na primeira visita à aba
      if (ST.aba === 'dados' && (ST.hc === undefined || !window.echarts)) {
        pinta();
        const [hc] = await Promise.all([ST.hc === undefined ? baixaHeadcount() : ST.hc, garanteECharts()]);
        ST.hc = hc;
      }
      pinta();
      return;
    }
    const sub = e.target.closest('[data-sub]');
    if (sub) { ST.sub = sub.dataset.sub; ST.pop = null; pintaPop(); pinta(); return; }
    const fb = e.target.closest('[data-fb]');
    if (fb) {
      const [qual, ci] = fb.dataset.fb.split(':');
      const col = +ci;
      ST.pop = (ST.pop && ST.pop.qual === qual && ST.pop.col === col)
        ? null : {qual, col, busca: '', foco: true};
      pintaPop(); return;
    }
    const fx = e.target.closest('[data-fx]');
    if (fx) {
      const [qual, ci] = fx.dataset.fx.split(':');
      delete ST.filtros[qual][+ci];
      ST.pop = null; pintaPop(); pinta(); return;
    }
    // Visualização de dados: locais e anos são seleção múltipla; contagem é uma só
    const hcl = e.target.closest('[data-hcloc]');
    if (hcl) {
      const k = hcl.dataset.hcloc, s = ST.hcSel.locais;
      if (k === '*') s.clear(); else if (s.has(k)) s.delete(k); else s.add(k);
      pinta(); return;
    }
    const hca = e.target.closest('[data-hcano]');
    if (hca) {
      const a = +hca.dataset.hcano, s = ST.hcSel.anosOff;
      if (s.has(a)) s.delete(a); else s.add(a);
      pinta(); return;
    }
    const hcc = e.target.closest('[data-hccomp]');
    if (hcc) { ST.hcSel.compor = hcc.dataset.hccomp; pinta(); return; }
    const hcs = e.target.closest('[data-hcsel]');
    if (hcs) { ST.hcSel.met = hcs.dataset.hcsel.split(':')[1]; pinta(); return; }
    // tabelas da Visualização: seção, linha (plantel/receptoras) e mês (anos) recolhíveis
    const alterna = (set, k) => { if (set.has(k)) set.delete(k); else set.add(k); };
    const hsec = e.target.closest('[data-hcsec]');
    if (hsec) { alterna(ST.hcSecFechada, hsec.dataset.hcsec); pinta(); return; }
    const hrow = e.target.closest('[data-hcrow]');
    if (hrow) { alterna(ST.hcAbertos, hrow.dataset.hcrow); pinta(); return; }
    const hmes = e.target.closest('[data-hcmes]');
    if (hmes) { alterna(ST.hcMesAberto, hmes.dataset.hcmes); pinta(); return; }
    // Resumo contábil: a linha abre/fecha a decomposição por animal
    const rres = e.target.closest('tr[data-resumo]');
    if (rres) { alterna(ST.resumoAbertos, rres.dataset.resumo); pinta(); return; }
    const hbtn = e.target.closest('[data-hcbtn]');
    if (hbtn && ST.hcCtx) {
      const [o, t] = hbtn.dataset.hcbtn.split(':');
      if (o === 'meses') {
        const todos = [...MES_CURTO.map((_, i) => String(i)), 'media'];
        const abrir = !todos.every(k => ST.hcMesAberto.has(k));
        todos.forEach(k => abrir ? ST.hcMesAberto.add(k) : ST.hcMesAberto.delete(k));
      } else {
        const ks = [...ST.hcCtx.locais, 'TOTAL'].map(k => `${t}:${k}`);
        const abrir = !ks.every(k => ST.hcAbertos.has(k));
        ks.forEach(k => abrir ? ST.hcAbertos.add(k) : ST.hcAbertos.delete(k));
      }
      pinta(); return;
    }
    const fz = e.target.closest('[data-fzerar]');
    if (fz) {
      ST.filtros[fz.dataset.fzerar] = {};
      ST.pop = null; pintaPop(); pinta(); return;
    }
    const ord = e.target.closest('[data-ord]');
    if (ord) {
      const [qual, ci] = ord.dataset.ord.split(':');
      // índice vazio = ordem natural da apuração (a do arquivo); 'd' = maior Δ
      if (ci === '' || ci === 'd') { ST.ordem[qual] = {col: ci || null, dir: 1}; pinta(); return; }
      const i = +ci, atual = ST.ordem[qual];
      ST.ordem[qual] = {col: i, dir: atual.col === i ? -atual.dir : 1};
      pinta(); return;
    }
    const fa = e.target.closest('[data-fpop]');
    if (fa && ST.pop) {
      const {qual, col} = ST.pop;
      if (fa.dataset.fpop === 'fecha') { ST.pop = null; pintaPop(); return; }
      if (fa.dataset.fpop === 'nenhum') delete ST.filtros[qual][col];
      else {
        // 'marcar' vale só pro que está visível na busca, que é o que se vê
        const ctx = ST.ctx[qual], b = norm(ST.pop.busca || '');
        const opts = opcoesDe(ctx.base, qual, ctx.txtDe, ctx.ordDe, col)
          .map(([t]) => t).filter(t => !b || norm(t).includes(b));
        ST.filtros[qual][col] = opts;
      }
      ST.pop.foco = false;
      pinta(); pintaPop(); return;
    }
    // clique fora fecha o menu — sem engolir o clique, que pode ser de outro botão
    if (ST.pop && !e.target.closest('#fpop')) { ST.pop = null; pintaPop(); }
    /* clique na célula corta/descorta o texto: a reticência resolve a largura
       da coluna, mas some com o valor. O title já mostra no hover; o clique
       serve pra quem quer ler sem segurar o mouse, e afeta só aquela célula —
       a altura das outras linhas não muda. */
    const st = e.target.closest('[data-mes-status]');
    if (st) {
      const [mes, acao] = st.dataset.mesStatus.split(':');
      const fechar = acao === 'fechar';
      const pend = fechar ? (movimentacaoDoMes(mes) || {movs: []}).movs
        .filter(m => (m.no_escopo || m.dono) && !ST.decisoes[`${mes}|${m.chave}`]).length : 0;
      const txt = fechar
        ? (pend ? `Fechar ${rotMes(mes)} com ${pend} movimentação(ões) ainda na fila?\n\n`
                  + 'Elas ficam sem classificação e o mês para de aceitar registro.'
                : `Fechar ${rotMes(mes)}? O mês para de aceitar registro.`)
        : `Reabrir ${rotMes(mes)}? Nada do que já foi classificado se perde.`;
      if (confirm(txt) && await mudaStatusMes(mes, fechar)) { topo(); pinta(); }
      return;
    }
    const rmm = e.target.closest('[data-rmman]');
    if (rmm) {
      const chave = rmm.dataset.rmman;
      if (confirm('Remover este lançamento manual?')) {
        const c = sb();
        if (c) {
          const { error } = await c.from('plantel_mov_classificacao').delete()
            .eq('mes', ST.mes).eq('chave', chave);
          if (error) { alert('não removeu: ' + error.message); return; }
        }
        delete ST.decisoes[`${ST.mes}|${chave}`];
        pinta();
      }
      return;
    }
    if (e.target.id === 'mAdd') {
      const nome = (document.getElementById('mNome').value || '').trim();
      const classe = document.getElementById('mClasse').value;
      const bruto = (document.getElementById('mValor').value || '').replace(/\./g, '').replace(',', '.');
      const valor = Number(bruto);
      const nota = (document.getElementById('mNota').value || '').trim();
      if (!nome) { alert('falta o nome do animal'); return; }
      if (!isFinite(valor) || !valor) { alert('falta o valor (ex.: 60000 ou -60000)'); return; }
      if (await lancaManual(ST.mes, nome, classe, valor, nota)) pinta();
      return;
    }
    const rei = e.target.closest('[data-reiniciar]');
    if (rei) {
      const mes = rei.dataset.reiniciar;
      const n = Object.keys(ST.decisoes).filter(k => k.startsWith(mes + '|')).length;
      if (confirm(`Apagar as ${n} classificação(ões) de ${rotMes(mes)} e recomeçar?\n\n`
                  + 'Elas voltam para a fila da aba Movimentações. Não dá pra desfazer.')) {
        if (await reiniciaMes(mes)) pinta();
      }
      return;
    }
    const rm = e.target.closest('[data-rm]');
    if (rm) {
      const mv = movimentacaoDoMes(ST.mes);
      const mov = mv && mv.movs.find(m => m.chave === rm.dataset.rm);
      if (!mov) return;
      const irmas = mv.movs.filter(x => x.chave_linha === mov.chave_linha).length;
      const efeito = mov.so_log ? ''
        : `\n\n${mov.nome} fica em ${rotMes(ST.mes)} com a linha do mês anterior `
          + `(cota, valor e status), como se a planilha não tivesse mudado`
          + (irmas > 1 ? ` — as ${irmas} movimentações dele no mês saem juntas.` : '.');
      const motivo = prompt(`Remover "${mov.nome}" das movimentações de ${rotMes(ST.mes)}?${efeito}`
                            + '\n\nMotivo (opcional):', '');
      if (motivo === null) return;
      if (await registra(ST.mes, mov, CLASSE_REMOVIDA, motivo.trim())) pinta();
      return;
    }
    const rest = e.target.closest('[data-restaura]');
    if (rest) {
      const chave = rest.dataset.restaura;
      const c = sb();
      if (c) {
        const { error } = await c.from('plantel_mov_classificacao').delete()
          .eq('mes', ST.mes).eq('chave', chave);
        if (error) { alert('não restaurou: ' + error.message); return; }
      }
      delete ST.decisoes[`${ST.mes}|${chave}`];
      pinta();
      return;
    }
    /* a ficha grava no OK, não na escolha: o `<select>` ao lado guarda a classe
       e só este clique registra — trocar de ideia antes do OK não custa nada */
    const ok = e.target.closest('[data-ok]');
    if (ok) {
      const chave = ok.dataset.ok;
      const sel = ok.closest('.ficha').querySelector(`[data-sel]`);
      const classe = sel ? sel.value : '';
      if (!classe) { alert('escolha a movimentação antes de confirmar'); return; }
      const mv = movimentacaoDoMes(ST.mes);
      const mov = mv && mv.movs.find(m => m.chave === chave);
      if (mov) { await registra(ST.mes, mov, classe, ''); pinta(); }
      return;
    }
    /* Conciliação: o clique na linha abre/fecha o detalhamento logo abaixo. Só
       mexe no DOM — redesenhar o painel por isso fazia a página pular. O select
       da classificação fica de fora: escolher a classe não é abrir a linha. */
    const conc = e.target.closest('tr[data-conc]');
    if (conc && !e.target.closest('select,button,input')) {
      const k = conc.dataset.conc, abre = !ST.concAbertos.has(k);
      if (abre) ST.concAbertos.add(k); else ST.concAbertos.delete(k);
      conc.classList.toggle('open', abre);
      conc.nextElementSibling.hidden = !abre;
      return;
    }
    const cel = e.target.closest('td.cort');
    if (cel) { cel.classList.toggle('aberta'); return; }
  });
  // a busca só encurta a lista do menu; a tabela não é redesenhada a cada tecla
  document.body.addEventListener('input', e => {
    if (e.target.id === 'fpopBusca' && ST.pop) {
      ST.pop.busca = e.target.value;
      ST.pop.foco = true;
      pintaPop();
    }
  });
  document.body.addEventListener('change', async e => {
    if (e.target.id === 'arqCanc') { await importaCancel(e); return; }
    if (e.target.dataset.fv != null && ST.pop) {
      marcaValor(ST.pop.qual, ST.pop.col, e.target.dataset.fv, e.target.checked);
      ST.pop.foco = false;
      pinta(); pintaPop(); return;
    }
    const reg = e.target.closest('[data-reg]');
    if (!reg) return;
    const mv = movimentacaoDoMes(ST.mes);
    const mov = mv.movs.find(m => m.chave === reg.dataset.reg);
    if (!mov || !reg.value) return;
    await registra(ST.mes, mov, reg.value, '');
    pinta();
  });
}

(async function boot(){
  /* Quem edita e o status dos meses têm de ser sabidos ANTES da primeira
     pintura: o topo nasce com (ou sem) Importar e Fechar mês, e com a tag
     aberto/fechado — e o topo não é redesenhado pelo pinta(). O status vinha
     depois, num carregaDecisoes().then(pinta): o painel se corrigia e o topo
     ficava no corte histórico, então todo mês fechado pela tela voltava a
     aparecer 'aberto' (com o botão Fechar mês) a cada recarga. São duas
     tabelas pequenas, em paralelo com a lista de meses. */
  [ST.disponiveis] = await Promise.all([listaMeses(), checaEditor(), carregaDecisoes()]);
  ST.mes = ST.disponiveis[ST.disponiveis.length - 1] || null;
  topo(); liga(); pinta();              // pinta já, mesmo sem o mês na mão
  /* O mês pedido primeiro e sozinho: é o que a aba Plantel precisa pra mostrar
     alguma coisa. O mês ANTERIOR só serve pra aba Movimentações comparar, então
     entra depois, sem segurar a primeira pintura. */
  await garanteMeses([ST.mes]);
  pinta();
  garantePar(ST.mes).then(pinta).then(() => garanteCancel(ST.mes)).then(pinta);
})();
