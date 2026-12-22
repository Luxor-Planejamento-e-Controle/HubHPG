-- Aba Embriões e Matrizes — a planilha do grupo "EMBRIÕES E MATRIZES", que o haras
-- atualizava à mão, passa a ser mantida pelo hub (tools/build_embrioes.py).
--
-- Leitura: o build publica embrioes.json, embrioes.xlsx e os PDFs no bucket hpg-data;
-- a policy do storage é hub_can(split_part(name,'.',1)), então quem baixa é quem tem
-- hub_can('embrioes') — admin, ou uma linha em user_dashboard_access com esse id.
--
-- Botão "Atualizar dados": pedido 'embrioes' na MESMA fila (hub_job). A policy que já
-- existe (hub_can(tipo)) resolve quem pede, o trigger hub_job_avisa_azure avisa a rota,
-- e a Azure roda o pipeline 'embrioes' do tools/pipelines_hub.py — desde que
-- HPG_HUB_JOB_TIPOS do Function App inclua 'embrioes'.
--
-- As duas checks valem só na criação da tabela: aba nova recria a lista inteira (mesma
-- receita de 20261015200000_gastos_casa e 20261016200000_hub_job_gastos).
alter table user_dashboard_access drop constraint if exists user_dashboard_access_dashboard_check;
alter table user_dashboard_access add constraint user_dashboard_access_dashboard_check
  check (dashboard in ('semanal','comite','auditoria','plantel','gastos','sgpg','gastos_casa','embrioes'));

alter table hub_job drop constraint if exists hub_job_tipo_check;
alter table hub_job add constraint hub_job_tipo_check
  check (tipo in ('semanal', 'comite', 'gastos', 'gastos_casa', 'embrioes'));
