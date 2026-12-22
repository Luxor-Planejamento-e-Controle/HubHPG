/* Hub HPG — porteiro da casca.
   Ordem: sessão Supabase -> allowlist + permissões -> baixa os snapshots do
   bucket privado -> só então o app.js monta o hub (window.hubBoot).

   O deck do comitê roda em iframe do MESMO origin (comite.html), então lê o
   spec pelo window.parent — não precisa de sessão própria nem de arquivo
   público. É por isso que o iframe tem src de verdade e não srcdoc: com srcdoc
   o caminho fica OPACO e o <script src="assets/..."> de dentro não resolve.

   file:// (demo local) pula tudo: usa o que os tools/build_*.py geraram na
   máquina. */
'use strict';

window.HUB = { sb:null, email:null, role:null, dashboards:[], offline:false };

const HUB_OFFLINE = location.protocol === 'file:';

/* Cada dashboard e o que ele busca no bucket privado.
   O nome do arquivo importa: a policy usa o prefixo antes do ponto pra decidir
   quem pode baixar (ver sql/hub_schema.sql).
     html -> vira window.HUB.<nome> (texto, entra por srcdoc)
     json -> vira window.HUB.<nome> (objeto, lido pelo iframe via window.parent) */
/* A auditoria de fontes NÃO entra aqui: é conferência interna e vive como Artifact,
   não como aba do hub. O bucket continua recebendo auditoria.html (backup e link
   direto), mas a casca web não a publica para os usuários do haras. */
const HUB_DATASETS = {
  semanal: { file:'semanal.html', html:'semanalHtml' },
  comite:  { file:'comite.json',  json:'comiteSpec'  },
  plantel: { file:'plantel.json', json:'plantelMov'  },
  /* Planilha do grupo "EMBRIÕES E MATRIZES" (tools/build_embrioes.py). O xlsx e os
     PDFs moram no mesmo bucket com o prefixo 'embrioes.' e a aba baixa por URL
     assinada na hora do clique — não entram aqui. */
  embrioes: { file:'embrioes.json', json:'embrioesSpec' },
  /* HTML autocontido, como o semanal. Quem publica é a rotina
     `publicar_gastos_haras` do Function App, que lê a planilha do Drive — não
     sai deste repo (ver o comentário no tools/publish_hub.py). */
  gastos:  { file:'gastos.html',  html:'gastosHtml'   },
  /* Gastos da Casa (Fazenda Pao Grande): o mesmo desenho, publicado pela rotina
     `publicar_gastos_casa` do Function App. */
  gastos_casa: { file:'gastos_casa.html', html:'gastosCasaHtml' },
  /* Sem snapshot: o SGPG lê e grava as tabelas sgpg_* direto, sob RLS. A entrada
     existe porque esta lista também é a das abas que o admin enxerga. */
  sgpg:    {},
};

/* Erro devolvido pelo GoTrue vem na URL (hash no fluxo implícito, query no PKCE)
   e o supabase-js limpa isso na inicialização. Capturar AGORA, antes disso,
   senão o link falho vira "voltou pro login e não disse nada". */
const HUB_URL_ERR = (function(){
  const p = new URLSearchParams(location.hash.replace(/^#/,''));
  const q = new URLSearchParams(location.search);
  const code = p.get('error_code') || q.get('error_code');
  const desc = p.get('error_description') || q.get('error_description')
            || p.get('error') || q.get('error');
  if(!code && !desc) return null;
  return { code, desc: (desc||'').replace(/\+/g,' ') };
})();

/* Token no hash = fluxo implícito, que é o que o `admin/generate_link` produz.
   O supabase-js com flowType:'pkce' RECUSA esse formato e joga o token fora.
   Manter PKCE (melhor: o token não passa pela URL no login por e-mail) e tratar
   o implícito na mão, só nesse caso. */
const HUB_URL_TOKENS = (function(){
  const p = new URLSearchParams(location.hash.replace(/^#/,''));
  const at = p.get('access_token'), rt = p.get('refresh_token');
  return at && rt ? { access_token: at, refresh_token: rt } : null;
})();

const HUB_TRAD = {
  otp_expired:      'Link expirado ou já usado. Peça um novo — cada link vale uma vez só.',
  access_denied:    'Link inválido ou já usado. Peça um novo.',
  server_error:     'O Supabase recusou o login. Confira Site URL e Redirect URLs.',
  validation_failed:'A URL de retorno não está liberada no Supabase (Redirect URLs).',
};

/* ---------- overlay de login ---------- */
function gateEl(){
  let o = document.getElementById('hub-gate');
  if(o) return o;
  o = document.createElement('div');
  o.id = 'hub-gate';
  o.innerHTML =
    '<div class="gate-box">'+
      '<img src="assets/pg-logo.png" alt="Haras Pao Grande" height="38">'+
      '<h2>Haras Pao Grande</h2>'+
      '<p>Entre com seu e-mail corporativo. Enviamos um link de acesso.</p>'+
      '<input id="gate-email" type="email" placeholder="voce@luxor.com.br" autocomplete="email">'+
      '<button id="gate-send" type="button">Enviar link</button>'+
      '<div id="gate-msg"></div>'+
    '</div>';
  document.body.appendChild(o);
  o.querySelector('#gate-send').addEventListener('click', sendLink);
  o.querySelector('#gate-email').addEventListener('keydown', e=>{ if(e.key==='Enter') sendLink(); });
  return o;
}
function showGate(msg, showForm){
  const o = gateEl();
  o.style.display = 'flex';
  // Erro que veio no link tem prioridade: é a única pista de por que não fechou.
  if(!msg && HUB_URL_ERR){
    msg = HUB_TRAD[HUB_URL_ERR.code] || HUB_URL_ERR.desc || 'Falha no link de acesso.';
    console.warn('[hub] erro no link:', HUB_URL_ERR.code, '—', HUB_URL_ERR.desc);
  }
  o.querySelector('#gate-msg').textContent = msg || '';
  const hide = showForm === false;
  o.querySelector('#gate-email').style.display = hide ? 'none' : '';
  o.querySelector('#gate-send').style.display  = hide ? 'none' : '';
}
function hideGate(){ const o=document.getElementById('hub-gate'); if(o) o.style.display='none'; }

function sendLink(){
  const email = (document.getElementById('gate-email').value||'').trim().toLowerCase();
  const msg = document.getElementById('gate-msg');
  if(!/^[^@\s]+@luxor\.com\.br$/.test(email)){ msg.textContent='Use um e-mail @luxor.com.br.'; return; }
  msg.textContent = 'Enviando...';
  /* shouldCreateUser:false — o hub é invite-only; magic-link não cria conta.
     A resposta é a MESMA pra e-mail liberado e não liberado: o site é público,
     então não pode servir de oráculo pra descobrir quem tem conta na Luxor. */
  window.HUB.sb.auth.signInWithOtp({ email, options:{ shouldCreateUser:false,
                                                      emailRedirectTo: location.origin + '/' } })
    .then(r => {
      const e = r.error;
      // Rate limit é do projeto inteiro, não diz nada sobre este e-mail — pode
      // aparecer sem virar oráculo, e evita clicar 10x achando que travou.
      if(e && (e.status === 429 || /rate limit/i.test(e.message))){
        msg.textContent = 'Muitos envios agora há pouco. Tente de novo em alguns minutos.';
        return;
      }
      if(e && !/not allowed|not found|signups? not allowed/i.test(e.message))
        console.warn('[hub] signInWithOtp:', e.status, e.message);
      msg.textContent = 'Se este e-mail estiver liberado, o link de acesso chegou na caixa de entrada.';
    });
}

/* ---------- permissões ---------- */
async function loadAccess(email){
  const sb = window.HUB.sb;
  const [{ data:me, error:meErr }, { data:acc, error:accErr }] = await Promise.all([
    sb.from('allowed_users').select('role,ativo,nome').eq('email', email).maybeSingle(),
    sb.from('user_dashboard_access').select('dashboard').eq('email', email),
  ]);
  // Consulta quebrada (tabela faltando, policy errada) não é a mesma coisa que
  // "não está na lista" — sem separar, erro de setup parece falta de convite.
  if(meErr) return { erro: 'Não consegui ler a allowlist: ' + meErr.message };
  if(accErr) return { erro: 'Não consegui ler as permissões: ' + accErr.message };
  if(!me)       return { erro: null };                   // autenticou, mas fora da lista
  if(!me.ativo) return { erro: null, inativo: true };
  const all = Object.keys(HUB_DATASETS);
  return { role: me.role, nome: me.nome,
           dashboards: me.role === 'admin' ? all : (acc||[]).map(r=>r.dashboard) };
}

/* ---------- snapshots do bucket privado ---------- */
async function loadData(dashboards){
  const sb = window.HUB.sb, bucket = window.HUB_BUCKET;
  await Promise.all(dashboards.map(async d => {
    const spec = HUB_DATASETS[d];
    if(!spec || !spec.file) return;
    // `.download()` do supabase-js não dá controle de cache, e o Cloudflare na
    // frente do bucket serve HIT mesmo com o objeto marcado 'Cache-Control:
    // no-store' (achado em 28/08/2026, checando os headers direto: CF-Cache-
    // Status: HIT). Uma correção nova podia ficar presa na borda por um tempo,
    // parecendo cache do navegador quando na verdade nem chegava lá.
    // URL assinada + query de cache-busting força os dois: o `cb=` muda a URL
    // completa a cada load (o CDN nunca acha a entrada velha) e `cache:
    // no-store` no fetch ignora o cache do navegador também.
    const { data: signed, error: signErr } =
      await sb.storage.from(bucket).createSignedUrl(spec.file, 60);
    if(signErr){ console.warn('[hub] snapshot ausente:', spec.file, signErr.message); return; }
    const bust = signed.signedUrl + (signed.signedUrl.includes('?') ? '&' : '?') + 'cb=' + Date.now();
    let res;
    try { res = await fetch(bust, { cache: 'no-store' }); }
    catch(e){ console.warn('[hub] falha ao baixar:', spec.file, e); return; }
    if(!res.ok){ console.warn('[hub] snapshot ausente:', spec.file, res.status); return; }
    try {
      const txt = await res.text();
      // Dado do plantel nunca vira arquivo público: fica só em memória. O HTML
      // do semanal entra por srcdoc; o spec do comitê é lido pelo iframe do deck
      // via window.parent.HUB.comiteSpec.
      if(spec.json) window.HUB[spec.json] = JSON.parse(txt);
      else window.HUB[spec.html] = txt;
    } catch(e){ console.warn('[hub] snapshot inválido:', spec.file, e); }
  }));
}

/* ---------- boot ---------- */
async function start(){
  if(HUB_OFFLINE || !window.SUPABASE_URL || !window.SUPABASE_ANON_KEY){   // demo local
    window.HUB.offline = true;
    window.HUB.dashboards = Object.keys(HUB_DATASETS);
    hideGate(); window.hubBoot(); return;
  }

  if(!window.supabase){
    showGate('Biblioteca do Supabase não carregou (assets/vendor/supabase.min.js).', false);
    return;
  }
  const sb = window.HUB.sb = window.supabase.createClient(
    window.SUPABASE_URL, window.SUPABASE_ANON_KEY,
    { auth:{ flowType:'pkce', detectSessionInUrl:true, persistSession:true, autoRefreshToken:true } });

  /* Quem já está montado não remonta. SIGNED_IN chega várias vezes (refresh de
     token, e o client do iframe avisando o do hub — mesmo origin, mesmo
     storageKey). Sem essa trava vira loop.
     Começa em undefined, NÃO em null: sem sessão o email também é null, e a
     trava engoliria a primeira chamada — o gate nunca apareceria. */
  let sessaoAtual;
  async function onSession(session){
    const email = session ? (session.user.email||'').toLowerCase() : null;
    if(email === sessaoAtual) return;
    sessaoAtual = email;
    if(!session){ window.HUB.email=null; showGate('', true); return; }
    try {
      const access = await loadAccess(email);
      // Falhou: volta pra "estado desconhecido" (undefined) pra um próximo
      // evento poder tentar de novo — inclusive um SIGNED_OUT.
      if(access.erro){
        sessaoAtual = undefined;
        console.error('[hub]', access.erro);
        showGate(access.erro, false); return;
      }
      if(!access.role){
        sessaoAtual = undefined;
        showGate(access.inativo ? 'Seu acesso ao hub está desativado.'
                                : 'Seu e-mail não está liberado no hub.', false);
        return;
      }
      Object.assign(window.HUB, { email, role:access.role, nome:access.nome,
                                  dashboards:access.dashboards });
      await loadData(access.dashboards);
      hideGate();
      window.hubBoot();
    } catch(e){
      // Nada escapa daqui: exceção sem tratamento deixaria a tela preta, porque
      // o .app só aparece depois do boot e o gate nunca seria mostrado.
      sessaoAtual = undefined;
      console.error('[hub] falha ao montar a sessão:', e);
      showGate('Não consegui carregar o hub. Recarregue a página.', false);
    }
  }

  if(HUB_URL_TOKENS){
    const { error:setErr } = await sb.auth.setSession(HUB_URL_TOKENS);
    // Tira o token da barra de endereços: fica no histórico e vaza em print.
    history.replaceState(history.state, '', location.pathname + location.search);
    if(setErr) console.error('[hub] setSession:', setErr.message);
  }

  const { data, error } = await sb.auth.getSession();
  if(error) console.error('[hub] getSession:', error.message);
  console.info('[hub] sessão:', data.session ? data.session.user.email : 'nenhuma',
               '| erro no link:', HUB_URL_ERR ? HUB_URL_ERR.code : 'nenhum');
  await onSession(data.session);
  sb.auth.onAuthStateChange((ev, session)=>{
    if(ev==='SIGNED_IN' || ev==='SIGNED_OUT') onSession(session);
  });
}

window.hubSignOut = function(){
  if(window.HUB.sb) window.HUB.sb.auth.signOut().then(()=>location.reload());
};

document.addEventListener('DOMContentLoaded', start);
