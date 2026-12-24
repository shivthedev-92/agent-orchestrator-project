export const MODELS = [
  { id: 'claude-opus-5-5',   name: 'Claude Opus 5.5',   meta: 'reasoning · 1M', provider: 'anthropic' },
  { id: 'claude-sonnet-5-5', name: 'Claude Sonnet 5.5', meta: 'balanced · 1M',  provider: 'anthropic' },
  { id: 'claude-haiku-5-5',  name: 'Claude Haiku 5.5',  meta: 'fast · 1M',      provider: 'anthropic' },
  { id: 'gpt-4o',      name: 'GPT-4o',            meta: 'general · 128k',   provider: 'openai' },
  { id: 'gpt-4o-mini', name: 'GPT-4o Mini',       meta: 'fast · 128k',      provider: 'openai' },
  { id: 'none',        name: 'No model',          meta: 'pass-through',     provider: 'none' },
];

export const MODEL_PROVIDERS = [
  { id: 'anthropic', name: 'Anthropic', models: ['claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5'] },
  { id: 'openai',    name: 'OpenAI',    models: ['gpt-4o', 'gpt-4o-mini'] },
  { id: 'none',      name: 'None',      models: ['none'] },
];
