-- SGPG Casa — quartos da Casa da Fazenda e valor cobrado em toda hospedagem (30/11/2026).
--
-- A Casa tem quartos: a tabela nasce VAZIA e a casa cadastra os dela pelo botão Quartos
-- do painel SGPG — Casa. A hospedagem marca quais quartos ocupa (`quartos`, ids de
-- sgpg_quarto); sem quarto marcado ela continua valendo para a Casa como um todo.
-- Quarto com hospedagem não se exclui pelo painel: desativa (sai da agenda e do
-- registro, o histórico guarda o nome).
--
-- `valor` passa a ser o valor cobrado de QUALQUER hospedagem (antes só locação). A
-- coluna é a mesma; muda o uso.
--
-- Mesma receita das outras tabelas sgpg_*: quem vê é hub_can('sgpg') — os dois painéis
-- (Haras e Casa) usam a permissão da aba 'sgpg' —; quem grava é hub_sgpg_editor();
-- autoria pelo banco (sgpg_autoria).

create table if not exists sgpg_quarto (
  id            bigint generated always as identity primary key,
  nome          text not null check (btrim(nome) <> ''),
  ordem         int not null default 0,
  ativo         boolean not null default true,
  criado_por    text,
  criado_em     timestamptz not null default now(),
  alterado_por  text,
  alterado_em   timestamptz not null default now()
);
create unique index if not exists sgpg_quarto_nome on sgpg_quarto (lower(btrim(nome)));

drop trigger if exists sgpg_quarto_autoria on sgpg_quarto;
create trigger sgpg_quarto_autoria before insert or update on sgpg_quarto
  for each row execute function public.sgpg_autoria();

alter table sgpg_quarto enable row level security;

drop policy if exists sgq_read on sgpg_quarto;
create policy sgq_read on sgpg_quarto for select to authenticated
  using ( public.hub_can('sgpg') );
drop policy if exists sgq_write on sgpg_quarto;
create policy sgq_write on sgpg_quarto for all to authenticated
  using ( public.hub_sgpg_editor() ) with check ( public.hub_sgpg_editor() );

alter table sgpg_hospedagem add column if not exists quartos bigint[] not null default '{}';
comment on column sgpg_hospedagem.quartos is 'ids de sgpg_quarto ocupados; vazio = a Casa sem quarto definido';
comment on column sgpg_hospedagem.valor is 'valor cobrado da hospedagem (qualquer tipo)';
