# Claude Autonomous Agent

Add-on que roda um agente [Claude](https://www.anthropic.com) em background dentro do seu Home Assistant, observando eventos e agindo com moderação.

## O que ele faz

- Assina o event bus do HA Core (`state_changed`) via WebSocket, usando o `SUPERVISOR_TOKEN` que o próprio Supervisor injeta (mesmo mecanismo do add-on "Home Assistant MCP Server").
- Por padrão, presta atenção em `binary_sensor` com `device_class` de problema (`problem`, `connectivity`, `safety`, `gas`, `smoke`, `moisture`), em entidades `update.*` que ficam disponíveis, e em qualquer entidade que caia para `unavailable`. Você pode restringir a uma lista fixa de entidades em `watch_entities`.
- A cada `poll_interval` segundos, se algo relevante aconteceu, manda o lote pro Claude com 3 ferramentas: `get_states` (ler mais contexto), `call_service` (agir) e `notify` (avisar você).
- **`call_service` só executa de verdade se `allow_service_calls` estiver `true`.** Por padrão o agente só observa e notifica — seguro para deixar ligado sem supervisão constante.

## Configuração

| Opção | Descrição |
|---|---|
| `anthropic_api_key` | Sua chave da API Anthropic (console.anthropic.com) |
| `model` | Modelo Claude a usar (ex.: `claude-sonnet-5`) |
| `poll_interval` | Intervalo em segundos entre lotes (10–3600) |
| `watch_entities` | Lista de `entity_id` a observar; vazio = usa o padrão descrito acima |
| `notify_service` | Serviço `notify.*` adicional pra usar além de `persistent_notification` (ex.: `notify.whatsapp`) |
| `allow_service_calls` | `true` para permitir que o agente execute ações reais, não só observe |
| `log_level` | Verbosidade do log |

## Segurança

Comece com `allow_service_calls: false` por alguns dias, olhe os logs e as notificações que o agente geraria, e só depois habilite ações reais.
