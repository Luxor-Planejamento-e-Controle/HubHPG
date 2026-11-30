-- SGPG Casa — quartos são POR HOSPEDAGEM (30/11/2026, mesma tarde da 20261130120000).
--
-- A 20261130120000 criou um cadastro de quartos da Casa (sgpg_quarto) e uma lista de ids
-- na hospedagem. Não é isso: o Arthur quer, em cada hospedagem, QUANTOS quartos ela usou
-- e o valor cobrado dela. Esta migration desfaz o cadastro e deixa `quartos` como número.
--
-- Rodada quando as duas tabelas estavam vazias (sgpg_quarto sem linha, nenhuma
-- hospedagem registrada) — trocar a coluna não perde nada.
--
-- `valor` segue como o valor cobrado da hospedagem, em qualquer tipo (comentário já
-- posto pela 20261130120000).

drop table if exists sgpg_quarto;

alter table sgpg_hospedagem drop column if exists quartos;
alter table sgpg_hospedagem add column quartos int check (quartos is null or quartos >= 1);
comment on column sgpg_hospedagem.quartos is 'quantos quartos a hospedagem usou';
