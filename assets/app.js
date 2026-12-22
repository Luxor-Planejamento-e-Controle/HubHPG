/* Hub HPG — casca web. Mesmo desenho do LuxorP&CHub (sidebar + rotas por hash),
   com a identidade do Haras Pao Grande.

   Três abas: Atualização Semanal (dashboard que o pipeline gera), Comitê Mensal
   (deck próprio) e Plantel / Movimentação (fechamento mensal do plantel). As duas
   últimas rodam em iframe de mesma origem, com página e estado próprios.

   Aba nova nasce como placeholder: entra em ROUTES com `soon:true` e os campos
   `fonte`/`hoje`, e vira tela de verdade quando ganha uma função de render. */
'use strict';

/* ---- rotas ---- */
const ICON = {
  home:'M3 11l9-8 9 8M5 10v10h5v-6h4v6h5V10',
  semanal:'M3 5h18v16H3zM3 9h18M8 3v4M16 3v4M8 14h3M8 17h6',
  comite:'M4 20V10M10 20V4M16 20v-7M22 20H2',
  plantel:'M4 20V8l8-5 8 5v12M9 20v-6h6v6',
  gastos:'M3 3v18h18M7 15l4-5 4 3 5-7',
  sgpg:'M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0zM7 6H4a3 3 0 0 0 3 4M17 6h3a3 3 0 0 1-3 4',
  embrioes:'M12 3c-3.6 0-6.5 5.4-6.5 10a6.5 6.5 0 0013 0C18.5 8.4 15.6 3 12 3z',
  /* Ícones dos SETORES (as pastas do menu, na tela de setores do Início — mesmo desenho
     do LuxorP&CHub). Nenhum repete o de uma aba: o setor não pode parecer um painel. */
  // ferradura: as rotinas do haras
  s_haras:'M5 20l-.6-7.5a7.6 7.6 0 0115.2 0L19 20M9.2 20l-.4-6.8a3.2 3.2 0 016.4 0l-.4 6.8M5 20h4.2M14.8 20H19',
  // camadas: o sistema do Pao Grande
  s_sgpg:'M12 4l8.5 4.5L12 13 3.5 8.5zM3.5 12.5L12 17l8.5-4.5M3.5 16.5L12 21l8.5-4.5',
  // carteira: os controles de gastos
  s_gastos:'M3 6.5A2.5 2.5 0 015.5 4H17v3M3 6.5V18a2 2 0 002 2h15V7H5.5A2.5 2.5 0 013 6.5zM16.5 13.5h.5',
};
const ROUTES = [
  {id:'', title:'Início', sub:'Hub do Haras Pao Grande', icon:'home', render:renderHome},
  {id:'semanal', title:'Atualização Semanal', sub:'Fechamento da semana — plantel, produção e receptoras', icon:'semanal', render:renderSemanal},
  {id:'comite', title:'Comitê Mensal', sub:'Relatório de desempenho estratégico — deck do mês', icon:'comite', render:renderComite},
  {id:'embrioes', title:'Embriões e Matrizes', sub:'Planilha do grupo — a nascer, sócios e vendidos, prenhezes',
   icon:'embrioes', render:renderEmbrioes},
  /* `nav` é o rótulo curto da barra lateral; `title` é o nome do arquivo que o
     controle usa, que é o que tem de aparecer no cabeçalho da página. Ao virar o
     ano, é aqui que o 2026 muda. */
  {id:'plantel', nav:'Plantel / Movimentação',
   title:'Plantel Haras Pao Grande - Movimentação Jan a Dez 2026', sub:'', icon:'plantel',
   render:renderPlantel},
  {id:'gastos', title:'Gastos', sub:'Orçado × realizado por natureza — Haras Pao Grande',
   icon:'gastos', render:renderGastos},
  /* SGPG em dois painéis (30/11/2026), na pasta SGPG: Haras e Casa. Os dois usam a
     MESMA permissão da aba 'sgpg' (`acesso`) — quem via o SGPG vê os dois, e as policies
     das tabelas sgpg_* seguem em hub_can('sgpg'). O id 'sgpg' continua sendo o do Haras
     para o link antigo (#/sgpg) abrir no mesmo lugar. */
  {id:'sgpg', nav:'Haras', title:'SGPG — Haras',
   sub:'Exposições e premiações', icon:'sgpg', render:el=>renderSgpg(el,'haras')},
  {id:'sgpg_casa', acesso:'sgpg', nav:'Casa', title:'SGPG — Casa',
   sub:'Hospedagens na Casa da Fazenda', icon:'home', render:el=>renderSgpg(el,'casa')},
  {id:'gastos_casa', nav:'Gastos Casa', title:'Gastos — Casa',
   sub:'Orçado × realizado por natureza — Casa da Fazenda Pao Grande', icon:'gastos',
   render:renderGastosCasa},
];
function allowed(){
  const ok=(window.HUB&&window.HUB.dashboards)||[];
  return ROUTES.filter(r=>!r.id||ok.includes(r.acesso||r.id));
}
const byId = id => allowed().find(r=>r.id===id) || ROUTES[0];

/* ---- menu em pastas (13/11/2026, mesma organização do LuxorP&CHub) ----
   Aqui mora só QUEM fica em qual pasta: id solto é link no primeiro nível; objeto é pasta.
   Aba nova que não entrar em lugar nenhum aparece solta no primeiro nível — nunca some
   do menu por esquecimento.
   A ORDEM é do menuDoUsuario (regra do Arthur, 18/11/2026, igual ao P&C): Início; abas
   soltas em ordem alfabética; pastas em ordem alfabética, com as abas de dentro também. */
/* Cada pasta é também um SETOR no Início: um cartão que abre `#/setor/<pasta>` com as
   abas dela. `icone` é a chave em ICON; pasta nova sem ícone cai no de pasta. */
const MENU = [
  '',
  {pasta:'haras', titulo:'Rotinas Haras', icone:'s_haras', itens:['semanal','comite','embrioes']},
  {pasta:'sgpg', titulo:'SGPG', icone:'s_sgpg', itens:['sgpg','sgpg_casa']},
  {pasta:'gastos', titulo:'Controles de gastos', icone:'s_gastos', itens:['gastos','gastos_casa']},
  'plantel',
];
const PASTA_ICO='M3 7.5A1.5 1.5 0 014.5 6H9.2l1.8 2h8.5A1.5 1.5 0 0121 9.5v8A1.5 1.5 0 0119.5 19h-15A1.5 1.5 0 013 17.5z';
const pastaDe = id => MENU.find(m=>typeof m==='object' && m.itens.includes(id));
// pastas abertas, por navegador (como o menu recolhido)
const pastasAbertas=()=>{try{return new Set(JSON.parse(localStorage.getItem('hpg-pastas')||'[]'));}catch(e){return new Set();}};
function salvaPastas(s){try{localStorage.setItem('hpg-pastas',JSON.stringify([...s]));}catch(e){}}

/* menu já resolvido pelo que o usuário pode abrir: [{rota}|{pasta, titulo, rotas}] */
function menuDoUsuario(){
  const ok=new Map(allowed().map(r=>[r.id,r]));
  const usados=new Set();
  const out=[];
  for(const m of MENU){
    if(typeof m==='string'){ if(ok.has(m)){ out.push({rota:ok.get(m)}); usados.add(m); } continue; }
    const rotas=m.itens.filter(id=>ok.has(id)).map(id=>ok.get(id));
    m.itens.forEach(id=>usados.add(id));
    if(rotas.length) out.push({pasta:m.pasta, titulo:m.titulo, icone:m.icone, rotas});
  }
  for(const [id,r] of ok) if(!usados.has(id)) out.push({rota:r});
  return ordenarMenu(out);
}
// rótulo do menu = `nav` (curto) quando existe, senão `title` — é o que a pessoa lê
const rotuloMenu=r=>r.nav||r.title;
const alfa=(a,b)=>a.localeCompare(b,'pt-BR',{sensitivity:'base'});
function ordenarMenu(out){
  const inicio=out.filter(m=>m.rota && !m.rota.id);
  const soltas=out.filter(m=>m.rota && m.rota.id).sort((a,b)=>alfa(rotuloMenu(a.rota),rotuloMenu(b.rota)));
  const pastas=out.filter(m=>m.pasta)
    .map(m=>({...m, rotas:[...m.rotas].sort((a,b)=>alfa(rotuloMenu(a),rotuloMenu(b)))}))
    .sort((a,b)=>alfa(a.titulo,b.titulo));
  return [...inicio, ...soltas, ...pastas];
}

function linkNav(r){
  const a=document.createElement('a'); a.href='#/'+r.id; a.className=r.soon?'locked':''; a.title=r.nav||r.title;
  a.innerHTML=`<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${ICON[r.icon]}"/></svg>`
    +`<span>${r.nav||r.title}</span>`+(r.soon?'<span class="badge">em breve</span>':'');
  return a;
}
function buildNav(){
  const nav=document.getElementById('nav'); nav.innerHTML='';
  const abertas=pastasAbertas();
  for(const m of menuDoUsuario()){
    if(m.rota){ nav.appendChild(linkNav(m.rota)); continue; }
    const g=document.createElement('div');
    g.className='pasta'+(abertas.has(m.pasta)?' aberta':''); g.dataset.pasta=m.pasta;
    const b=document.createElement('button'); b.type='button'; b.className='pasta-cab'; b.title=m.titulo;
    b.setAttribute('aria-expanded', abertas.has(m.pasta)?'true':'false');
    b.innerHTML=`<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="${PASTA_ICO}"/></svg><span>${m.titulo}</span>`+
      `<svg class="seta" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6-6 6"/></svg>`;
    b.onclick=()=>{
      const s=pastasAbertas();
      const abre=!g.classList.contains('aberta');
      g.classList.toggle('aberta',abre); b.setAttribute('aria-expanded',abre?'true':'false');
      abre?s.add(m.pasta):s.delete(m.pasta); salvaPastas(s);
    };
    const filhos=document.createElement('div'); filhos.className='pasta-itens';
    m.rotas.forEach(r=>filhos.appendChild(linkNav(r)));
    g.append(b,filhos); nav.appendChild(g);
  }
}
function router(){
  const id=(location.hash.replace(/^#\/?/,'')||'');
  // `#/setor/<pasta>`: a tela do setor. Setor que o usuário não enxerga (nenhuma aba
  // liberada lá dentro) não existe para ele: cai no Início, como uma aba qualquer.
  const setor=id.startsWith('setor/') && setorDoUsuario(id.slice(6));
  const r=setor ? {id, title:setor.titulo, render:el=>renderSetor(el,setor), pasta:setor.pasta}
                : byId(id);
  document.getElementById('pageTitle').textContent=r.title;
  document.querySelectorAll('#nav a').forEach(a=>a.classList.toggle('active',a.getAttribute('href')==='#/'+id));
  // a pasta da aba aberta abre junto (link direto, Início, tela do setor) — e fica aberta
  const p=r.pasta ? {pasta:r.pasta} : pastaDe(r.id), g=p && document.querySelector(`#nav .pasta[data-pasta="${p.pasta}"]`);
  if(g && !g.classList.contains('aberta')){
    g.classList.add('aberta'); g.querySelector('.pasta-cab').setAttribute('aria-expanded','true');
    const s=pastasAbertas(); s.add(p.pasta); salvaPastas(s);
  }
  const c=document.getElementById('content'); c.className='content'; c.innerHTML='';
  (r.render||renderPlaceholder)(c,r); window.scrollTo(0,0);
}

/* ---- Início: setores (15/12/2026, mesmo desenho do LuxorP&CHub) ----
   O Início mostra um cartão por SETOR (as pastas do menu). O setor abre a sua tela
   (`#/setor/<pasta>`), com um cartão por aba. As abas soltas, que não têm setor, ficam
   numa faixa de "Acesso direto" em cima dos setores. Tudo sai do menuDoUsuario: quem não
   tem acesso a nenhuma aba de um setor não vê o setor, e aba nova aparece aqui sozinha.
   O nome no cartão é o do menu (`nav`, senão `title`), como era antes. */
const svgIco=(d,cls='ico')=>`<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg>`;
const SETA='M5 12h14M13 6l6 6-6 6';
const qtdPaineis=n=>n===1?'1 painel':n+' painéis';
const setorDoUsuario=pasta=>menuDoUsuario().find(m=>m.pasta===pasta);
/* Dentro do setor o nome dele não precisa se repetir em cada cartão:
   "SGPG — Haras" vira "Haras". */
function tituloNoSetor(t,setor){
  const s=setor.titulo;
  if(t.startsWith(s+' — ')) return t.slice(s.length+3);
  if(t.endsWith(' — '+s))   return t.slice(0,-(s.length+3));
  return t;
}
function cartaoPainel(r,titulo){
  return `<a class="painel-card" href="#/${r.id}">
      <span class="painel-ico">${svgIco(ICON[r.icon])}</span>
      <span class="painel-txt"><b>${titulo||rotuloMenu(r)}</b>${r.sub?`<small>${r.sub}</small>`:''}</span>
      ${r.soon?'<span class="pill soon">em breve</span>':''}
      ${svgIco(SETA,'seta')}</a>`;
}
function renderHome(el){
  const menu=menuDoUsuario();
  const setores=menu.filter(m=>m.pasta);
  const soltas=menu.filter(m=>m.rota && m.rota.id).map(m=>m.rota);
  const cartaoSetor=m=>{
    const nomes=m.rotas.map(r=>tituloNoSetor(rotuloMenu(r),m));
    return `<a class="setor-card" href="#/setor/${m.pasta}">
      <span class="setor-topo">
        <span class="setor-ico">${svgIco(ICON[m.icone]||PASTA_ICO)}</span>
        <span class="setor-qtd">${qtdPaineis(m.rotas.length)}</span>
      </span>
      <h2>${m.titulo}</h2>
      <span class="setor-itens">${nomes.join('<i>·</i>')}</span>
      <span class="setor-abrir">Abrir ${svgIco(SETA,'seta')}</span></a>`;
  };
  el.innerHTML=`<div class="hero home-hero"><h1>Haras Pao Grande</h1>
      <p>Escolha um setor para ver os painéis dele.</p></div>
    ${soltas.length?`<h2 class="home-pasta home-pasta-topo">Acesso direto</h2>
      <div class="paineis">${soltas.map(r=>cartaoPainel(r)).join('')}</div>
      <h2 class="home-pasta">Setores</h2>`:''}
    <div class="setores">${setores.map(cartaoSetor).join('')}</div>`;
}
function renderSetor(el,setor){
  el.innerHTML=`<a class="voltar" href="#/">${svgIco('M19 12H5M11 6l-6 6 6 6','ico')}Início</a>
    <div class="setor-cab">
      <span class="setor-ico">${svgIco(ICON[setor.icone]||PASTA_ICO)}</span>
      <div><h1>${setor.titulo}</h1><p>${qtdPaineis(setor.rotas.length)}</p></div>
    </div>
    <div class="paineis">${setor.rotas.map(r=>cartaoPainel(r,tituloNoSetor(rotuloMenu(r),setor))).join('')}</div>`;
}

/* ---- placeholder ----
   Aba que ainda não existe. Mostra a fonte que vai alimentar e de onde o dado
   sai hoje — nada de gráfico de mentira nem número de exemplo, que é o tipo de
   coisa que depois alguém lê como se fosse o painel. */
function renderPlaceholder(el,r){
  el.innerHTML=`
    <div class="card" style="max-width:720px">
      <div class="card-title">
        <svg class="ico" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#CA9703" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${ICON[r.icon]}"/></svg>
        <h2>${r.title}</h2><span class="pill soon" style="margin-left:auto">em breve</span>
      </div>
      <p style="margin:0 0 18px;color:var(--ink-2)">${r.sub}.</p>
      <div class="grid g-2" style="gap:12px">
        <div><div class="label" style="font-size:10px;letter-spacing:.12em;text-transform:uppercase;color:var(--ink-3);margin-bottom:5px">Base que vai alimentar</div>
          <div style="font-size:13px">${r.fonte}</div></div>
        <div><div class="label" style="font-size:10px;letter-spacing:.12em;text-transform:uppercase;color:var(--ink-3);margin-bottom:5px">Como é hoje</div>
          <div style="font-size:13px">${r.hoje}</div></div>
      </div>
      <div class="banner" style="margin:20px 0 0">O layout ainda não está definido — a tela entra quando a
        referência do que mostrar estiver fechada.</div>
    </div>`;
}

/* ---- Atualização Semanal ----
   O dashboard_semanal.html já é autocontido e já usa a paleta do haras — não há
   re-skin, só o embed. O build (hub/tools/build_semanal.py) copia a saída do
   pipeline e esconde o cabeçalho interno, que duplicaria o título da aba.
   Na fase gold o HTML vem do bucket privado e entra por `srcdoc`.

   Altura do iframe acompanha o conteúdo (classe .auto-h) — achado em 28/08/2026:
   com altura fixa (100vh), o dashboard rolava por dentro do iframe E a página do
   hub rolava por fora, duas barras pro mesmo conteúdo. srcdoc é mesma origem, dá
   pra ler contentDocument e medir. Reajusta de novo quando o conteúdo muda de
   altura (troca de semana, modo de edição), via ResizeObserver no body de dentro. */
function _ajustaAlturaEmbed(f){
  const doc=f.contentDocument;
  if(!doc||!doc.documentElement) return;
  const ajusta=()=>{
    const h=Math.max(doc.documentElement.scrollHeight, doc.body?doc.body.scrollHeight:0);
    f.style.setProperty('--embed-h', h+'px');
  };
  ajusta();
  try{ new ResizeObserver(ajusta).observe(doc.body||doc.documentElement); }
  catch(e){ /* sem ResizeObserver, fica só na medida inicial + no load */ }
}

/* Estilo da barra "Atualizar dados" DENTRO do painel embutido. O iframe não
   carrega o theme.css do hub, e o `button{}` genérico do painel pintaria o botão
   de azul — por isso as regras vão junto, com as variáveis do próprio painel. */
const HJ_CSS_EMBED=`
.hj-slot{margin-right:auto;display:flex;align-items:center}
.hj-barra{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.hj-btn{background:var(--amber,#CA9703);color:#1a1300;border:0;border-radius:8px;
  padding:8px 14px;font-size:14px;font-weight:600;cursor:pointer}
.hj-btn:hover:not(:disabled){filter:brightness(1.08)}
.hj-btn:disabled{opacity:.45;cursor:default}
.hj-estado{font-size:12.5px;color:var(--mut,#93AABC)}
.hj-estado.espera{color:var(--amber,#CA9703)}
.hj-estado.ok{color:var(--pos,#4CC38A)}
.hj-estado.erro{color:var(--neg,#F07A7A)}
.hj-log{background:none;border:1px solid var(--line,#1B486B);color:var(--mut,#93AABC);
  border-radius:7px;padding:5px 10px;font-size:12px;cursor:pointer}
/* fora das exportações: "Exportar imagem" clona o <header> para dentro de #capa
   levando os <style> da página (este incluso), e o PDF sai por @media print */
#capa .hj-slot{display:none !important}
@media print{.hj-slot{display:none !important}}`;

/* Põe a barra na MESMA linha da barra de ferramentas do painel (seletor de
   semana, Editar, Exportar…), no lado esquerdo que o build deixa vazio ao
   esconder a marca. Antes ela vivia numa faixa própria acima do iframe e ficava
   solta, desalinhada do resto. Devolve false se o painel não tem <header> — aí
   quem chama cai na faixa de cima. */
function _barraNoEmbed(f){
  const doc=f.contentDocument;
  const header=doc&&doc.querySelector('header');
  if(!header) return false;
  if(!doc.getElementById('hj-estilo')){
    const st=doc.createElement('style'); st.id='hj-estilo'; st.textContent=HJ_CSS_EMBED;
    doc.head.appendChild(st);
  }
  const slot=doc.createElement('div'); slot.className='hj-slot';
  header.insertBefore(slot, header.firstChild);
  window.HubJob.barra(slot,'semanal',{aoTerminar:()=>location.reload()});
  return true;
}

function renderSemanal(el){
  el.classList.add('flush');
  /* Atualizar aqui = enfileirar um pedido (assets/hubjob.js). O pipeline lê o
     Drive em G:, então quem executa é o agente na máquina que tem o Drive; o
     botão não tem como retroagir semana nenhuma, porque não manda data — a
     janela sai do último snapshot congelado e o PGSemanal.py recusa refazer
     semana já fechada. */
  const f=document.createElement('iframe');
  f.className='embed auto-h'; f.title='Atualização Semanal';
  let montou=false;
  f.addEventListener('load',()=>{
    _ajustaAlturaEmbed(f);
    if(!window.HubJob||montou) return;
    montou=true;
    if(!_barraNoEmbed(f)){
      const topo=document.createElement('div');
      topo.className='hj-topo';
      el.insertBefore(topo,f);
      window.HubJob.barra(topo,'semanal',{aoTerminar:()=>location.reload()});
    }
  });
  const html=window.HUB&&window.HUB.semanalHtml;
  if(html) f.srcdoc=html; else f.src='assets/semanal/dashboard.html';
  el.appendChild(f);
}

/* ---- Gastos ----
   Mesmo embed da Atualização Semanal: HTML autocontido, `srcdoc` e altura
   acompanhando o conteúdo. O painel já vem com a marca e o título internos
   escondidos pelo empacotador — a topbar daqui é quem identifica a aba.

   Sem o HTML do bucket não há fallback local: diferente do semanal, este painel
   não tem cópia em assets/, porque quem o gera é a rotina do Function App.

   O CADASTRO DE NATUREZAS mora dentro desta aba, e não numa aba própria: é o mesmo
   desenho do Controle de Pagamentos do Hub P&C — "Editar cadastro" troca o painel pelo
   formulário, "Voltar ao painel" desfaz. Quem cuida do painel é quem cuida do cadastro,
   e uma aba separada no menu escondia que os dois são a mesma coisa (pedido da
   Controladoria em 15/10/2026). O botão aparece para todos que veem Gastos; quem não é
   editor (gastos_editores) abre o formulário em modo consulta — a policy do banco é que
   decide quem grava. */
function renderGastos(el, _r, modo){
  _painelComCadastro(el, modo, {
    html: window.HUB&&window.HUB.gastosHtml, titulo:'Gastos', rotina:'publicar_gastos_haras',
    tipo:'gastos', cadastro:'naturezas.html', render: m=>renderGastos(el, _r, m)
  });
}

/* O painel publicado (srcdoc) com a faixa "Editar cadastro de naturezas" + "Atualizar
   dados" acima; em modo 'cadastro', o formulário no lugar dele com "← Voltar ao painel".
   É o que as abas Gastos e Gastos Casa têm em comum: muda só de onde vem o HTML, qual
   cadastro abre e o tipo do pedido.

   "Atualizar dados" é a MESMA barra do semanal (hubjob.js): grava um pedido em hub_job
   com `tipo` = id do painel, e a rotina do Automacoes publica o painel de novo (repo de
   deploy, hpg_hub_job, roteia). Terminado, recarrega a página — é o que traz o HTML novo
   do bucket. A barra aparece também sem painel publicado: é como se publica o primeiro. */
function _painelComCadastro(el, modo, p){
  el.classList.add('flush');
  el.innerHTML='';
  const topo=document.createElement('div');
  topo.className='hj-topo gc-topo';
  el.appendChild(topo);

  if(modo==='cadastro'){
    topo.innerHTML='<button type="button" class="gc-btn" id="gcVoltar">← Voltar ao painel</button>'
      + '<span class="gc-dica">Cadastro de naturezas — o que for gravado aqui vale a partir '
      + 'da próxima publicação do painel (para publicar já, volte ao painel e use '
      + '<b>Atualizar dados</b>).</span>';
    const f=document.createElement('iframe');
    f.className='embed'; f.title='Cadastro de naturezas';
    f.src=p.cadastro;
    el.appendChild(f);
    document.getElementById('gcVoltar').onclick=()=>{
      if(_cadastroComAlteracoes(f)
         && !confirm('Há alterações no cadastro que não foram gravadas. Voltar ao painel mesmo assim?')) return;
      p.render();
    };
    return;
  }

  topo.innerHTML='<button type="button" class="gc-btn" id="gcCadastro">Editar cadastro de naturezas</button>';
  document.getElementById('gcCadastro').onclick=()=>p.render('cadastro');
  if(window.HubJob) window.HubJob.barra(topo, p.tipo, {aoTerminar:()=>location.reload()});

  if(!p.html){
    el.insertAdjacentHTML('beforeend','<div class="empty"><div class="big">◔</div><div>Painel ainda não '
      + 'publicado.<br>A rotina <code>' + p.rotina + '</code> sobe o arquivo todo dia útil '
      + 'de manhã — ou peça agora em <b>Atualizar dados</b>, acima.</div></div>');
    return;
  }
  const f=document.createElement('iframe');
  f.className='embed auto-h'; f.title=p.titulo;
  f.addEventListener('load',()=>_ajustaAlturaEmbed(f));
  f.srcdoc=p.html;
  el.appendChild(f);
}

/* O formulário tem alterações não gravadas? Pergunta à própria página (mesma origem).
   Se não der para perguntar — página ainda carregando, ou erro ao abrir —, responde que
   não: nesse caso não há o que perder, e travar o "Voltar" prenderia a pessoa na tela. */
function _cadastroComAlteracoes(f){
  try{
    const c=f.contentWindow&&f.contentWindow.NAT_CADASTRO;
    return !!(c&&c.mudou());
  }catch(e){ return false; }
}

/* ---- Comitê Mensal ----
   Deck próprio (comite.html): 16:9, navegação por seta, modo apresentação e
   export PPTX. Entra em iframe porque é uma apresentação, não uma página do
   hub — dentro dele a topbar e a sidebar só atrapalhariam. */
function renderComite(el){
  el.classList.add('flush');
  el.innerHTML=`<iframe class="embed" src="comite.html" title="Comitê Mensal"></iframe>`;
}

/* ---- Embriões e Matrizes ----
   A planilha "EMBRIÕES E MATRIZES" que o haras manda no grupo, agora mantida aqui.
   Quem monta é tools/build_embrioes.py (botão "Atualizar dados" -> pedido 'embrioes'
   na Azure): parte da planilha guardada no bucket e aplica o que a estação de monta
   mudou. A tela só mostra o que veio no embrioes.json e baixa os arquivos gerados
   (xlsx e PDFs, também no bucket, sob a mesma policy hub_can('embrioes')). */
function renderEmbrioes(el){
  const s=window.HUB&&window.HUB.embrioesSpec;
  const esc=v=>String(v==null?'':v).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const topo=document.createElement('div');
  topo.className='hj-topo emb-topo';
  el.appendChild(topo);
  if(window.HubJob) window.HubJob.barra(topo,'embrioes',{aoTerminar:()=>location.reload()});
  if(!s||!s.abas){
    el.insertAdjacentHTML('beforeend','<div class="card"><p class="desc">A planilha ainda não foi publicada no hub.</p></div>');
    return;
  }
  const arquivos=[{obj:s.xlsx.obj, arquivo:s.xlsx.arquivo, rot:'Excel'}]
    .concat((s.pdfs||[]).map(p=>({obj:p.obj, arquivo:p.arquivo, rot:'PDF — '+p.arquivo.replace(/\s\d{2}-\d{2}-\d{4}\.pdf$/,'')})));
  const baixa=document.createElement('div');
  baixa.className='emb-baixa';
  baixa.innerHTML=arquivos.map((a,i)=>`<button type="button" class="btn-ghost" data-i="${i}">${esc(a.rot)}</button>`).join('');
  topo.appendChild(baixa);
  baixa.addEventListener('click',async ev=>{
    const b=ev.target.closest('button[data-i]'); if(!b) return;
    const a=arquivos[+b.dataset.i], sb=window.HUB&&window.HUB.sb;
    if(!sb){ alert('Disponível só no hub publicado.'); return; }
    b.disabled=true;
    try{
      const {data,error}=await sb.storage.from(window.HUB_BUCKET).createSignedUrl(a.obj,60,{download:a.arquivo});
      if(error) throw error;
      const l=document.createElement('a'); l.href=data.signedUrl; l.download=a.arquivo;
      document.body.appendChild(l); l.click(); l.remove();
    }catch(e){ alert('Não consegui baixar '+a.arquivo+': '+(e.message||e)); }
    finally{ b.disabled=false; }
  });

  const quando=(()=>{try{return new Date(s.gerado_em).toLocaleString('pt-BR',{day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'});}catch(e){return s.gerado_em;}})();
  const seg=document.createElement('div');
  seg.className='seg emb-seg';
  seg.innerHTML=s.abas.map((a,i)=>`<button type="button" data-i="${i}">${esc(a.aba)} <span class="emb-n">${a.linhas.length}</span></button>`).join('');
  const card=document.createElement('div');
  card.className='card emb-card';
  el.appendChild(seg); el.appendChild(card);
  const mostra=i=>{
    [...seg.children].forEach((b,j)=>b.classList.toggle('on',j===i));
    const a=s.abas[i];
    card.innerHTML=`<div class="emb-titulo">${esc(a.titulo)}</div>
      <div class="tbl-wrap"><table class="data emb"><thead><tr>${a.colunas.map(c=>`<th>${esc(c)}</th>`).join('')}</tr></thead>
      <tbody>${a.linhas.map(l=>`<tr>${l.map(v=>`<td>${esc(v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  };
  seg.addEventListener('click',ev=>{const b=ev.target.closest('button[data-i]'); if(b) mostra(+b.dataset.i);});
  mostra(0);

  const mud=s.mudancas||[];
  const rot={entrou:'entrou',saiu:'saiu',mudou:'mudou'};
  el.insertAdjacentHTML('beforeend',`<div class="card emb-card">
    <div class="card-title"><h2>Última atualização</h2><span class="muted">${esc(quando)}</span></div>
    ${mud.length?`<div class="tbl-wrap"><table class="data emb"><thead><tr><th>Mudança</th><th>Aba</th><th>Embrião</th><th>Motivo</th></tr></thead>
      <tbody>${mud.map(m=>`<tr><td><span class="emb-tag ${esc(m.tipo)}">${esc(rot[m.tipo]||m.tipo)}</span></td><td>${esc(m.aba)}</td><td>${esc(m.animal)}</td><td>${esc(m.detalhe)}</td></tr>`).join('')}</tbody></table></div>`
      :`<p class="desc">Sem mudanças em relação à planilha anterior.</p>`}
  </div>`);
}

/* ---- Plantel / Movimentação ----
   Página própria (plantel.html) em iframe de mesma origem, pelo mesmo motivo do
   deck: ela tem abas internas e estado próprio, e assim a casca não carrega a
   tela do mini-sistema. Mesma origem é o que dá acesso a window.parent.HUB — a
   sessão do Supabase pra gravar a classificação da fila e, em produção, o
   artefato que o porteiro baixou do bucket privado.
   Altura fixa (não .auto-h como o semanal): a página tem rolagem interna por
   painel, então medir o conteúdo faria o iframe crescer sem fim. */
function renderPlantel(el){
  el.classList.add('flush');
  const f=document.createElement('iframe');
  f.className='embed'; f.title='Plantel / Movimentação';
  f.src='plantel.html';
  el.appendChild(f);
}

/* ---- SGPG ----
   O sistema da Pao Grande, módulo a módulo (sgpg.html). Iframe pela mesma razão
   do plantel: abas e estado próprios, e a sessão vem de window.parent.HUB.
   `painel` escolhe os módulos: haras (exposições) ou casa (hospedagens). */
function renderSgpg(el, painel){
  el.classList.add('flush');
  const f=document.createElement('iframe');
  f.className='embed'; f.title=painel==='casa'?'SGPG — Casa':'SGPG — Haras';
  f.src='sgpg.html?painel='+painel;
  el.appendChild(f);
}

/* ---- Gastos Casa ----
   O mesmo desenho da aba Gastos (Haras): o painel publicado pela rotina
   `publicar_gastos_casa` e, de dentro dele, o cadastro de naturezas DA CASA
   (`naturezas.html?painel=casa` — documento `naturezas_casa`, os mesmos editores do
   Haras). */
function renderGastosCasa(el, _r, modo){
  _painelComCadastro(el, modo, {
    html: window.HUB&&window.HUB.gastosCasaHtml, titulo:'Gastos — Casa',
    rotina:'publicar_gastos_casa', tipo:'gastos_casa', cadastro:'naturezas.html?painel=casa',
    render: m=>renderGastosCasa(el, _r, m)
  });
}

/* ---- sidebar: desktop colapsa pra ícone, mobile vira drawer ----
   Mesmo botão (#collapseBtn), comportamento diferente por breakpoint: em
   ≤760px a sidebar sai do grid (CSS) e vira overlay fixo, então "colapsar"
   não faz sentido — o botão abre/fecha o drawer por cima do conteúdo, com um
   scrim pra fechar tocando fora e fechamento automático ao navegar. Mesma
   receita do LuxorP&CHub — achado em 31/08/2026 que esta casca (HUB HPG) é um
   site PRÓPRIO, separado, que nunca tinha recebido o fix (só o dashboard
   embutido dentro dela tinha sido corrigido). */
(function collapse(){
  const btn=document.getElementById('collapseBtn'), app=document.querySelector('.app');
  const mq=window.matchMedia('(max-width:760px)');
  const scrim=document.createElement('div');
  scrim.className='nav-scrim';
  app.appendChild(scrim);
  const closeDrawer=()=>{app.classList.remove('nav-open');document.body.style.overflow='';};
  const openDrawer=()=>{app.classList.add('nav-open');document.body.style.overflow='hidden';};
  const collapsedSalvo=()=>localStorage.getItem('hpg-collapsed')==='1';
  if(!mq.matches && collapsedSalvo())app.classList.add('collapsed');
  btn.onclick=()=>{
    if(mq.matches){
      app.classList.contains('nav-open')?closeDrawer():openDrawer();
    }else{
      app.classList.toggle('collapsed');
      localStorage.setItem('hpg-collapsed',app.classList.contains('collapsed')?'1':'0');
    }
  };
  scrim.onclick=closeDrawer;
  document.getElementById('navCloseBtn').onclick=closeDrawer;
  // #nav é recriado a cada buildNav() — delegação no container pega os links novos também
  document.getElementById('nav').addEventListener('click',e=>{if(e.target.closest('a'))closeDrawer();});
  mq.addEventListener('change',e=>{
    closeDrawer();
    app.classList.toggle('collapsed',!e.matches && collapsedSalvo());
  });
})();

/* ---- boot ----
   Offline sobe direto. Quando entrar o porteiro (assets/auth.js, fase gold),
   é ele quem chama hubBoot() depois da sessão — igual ao LuxorP&CHub. */
let booted=false;
window.hubBoot=function(){
  document.body.classList.add('hub-ready');
  if(booted){buildNav();router();return;}
  booted=true;
  const chip=document.getElementById('userChip'), out=document.getElementById('signOut');
  if(window.HUB&&window.HUB.email){
    const nome=window.HUB.nome||window.HUB.email.split('@')[0];
    document.getElementById('userName').textContent=nome;
    document.getElementById('userAvatar').textContent=
      nome.split(/[\s.]+/).slice(0,2).map(s=>s[0]||'').join('').toUpperCase();
    chip.hidden=false; out.hidden=false; out.onclick=window.hubSignOut;
  }
  buildNav();
  window.addEventListener('hashchange',router);
  router();
};
if(window.HUB&&window.HUB.offline) window.hubBoot();
