#!/usr/bin/with-contenv bashio
# shellcheck shell=bash

bashio::log.info "Iniciando Claude Autonomous Agent..."

export ANTHROPIC_API_KEY
ANTHROPIC_API_KEY=$(bashio::config 'anthropic_api_key')
export CLAUDE_MODEL
CLAUDE_MODEL=$(bashio::config 'model')
export POLL_INTERVAL
POLL_INTERVAL=$(bashio::config 'poll_interval')
export NOTIFY_SERVICE
NOTIFY_SERVICE=$(bashio::config 'notify_service')
export ALLOW_SERVICE_CALLS
ALLOW_SERVICE_CALLS=$(bashio::config 'allow_service_calls')
export LOG_LEVEL
LOG_LEVEL=$(bashio::config 'log_level')
export WATCH_ENTITIES
WATCH_ENTITIES=$(bashio::config 'watch_entities | join(",")')

if bashio::config.is_empty 'anthropic_api_key'; then
    bashio::log.fatal "Configure 'anthropic_api_key' nas opções do add-on antes de iniciar."
    bashio::exit.nok
fi

exec python3 /app/agent.py
