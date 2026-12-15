# Kydra — addon para Stremio e Nuvio


## Deploy na Vercel

Esta versão foi importada do ZIP fornecido e executa o Flask em uma Vercel Function Python. Os arquivos em `public/static/` são servidos pela Vercel; mantenha-os sincronizados com `app/static/` ao alterá-los. Para publicar:

1. Importe este repositório na Vercel, com **Root Directory** na raiz e sem sobrescrever os comandos de build/output. Selecione o framework **Flask** nas configurações do projeto; `pyproject.toml` aponta para `wsgi:app` e declara as dependências, e `.python-version` seleciona Python 3.12. `requirements.txt` contém a mesma lista para instalações locais; mantenha as duas listas sincronizadas. Remova configurações antigas de build/output ou reescrita que substituam o preset.
2. Em **Settings → Environment Variables**, configure, se necessárias, as variáveis descritas em “Chaves e disponibilidade” (por exemplo, `TMDB_API_KEY` e `FILMOQUIZ_DEVICE_ID`). Não inclua segredos no Git. Não copie `RENDER_EXTERNAL_URL` para a Vercel: essa variável substituiria a origem dos links.
3. Faça o deploy e verifique `/health`, `/`, `/manifest.json`, um arquivo em `/static/` e a reprodução real num cliente compatível. A disponibilidade das fontes depende dos serviços externos e do acesso de rede da Vercel.

A função tem duração máxima configurada de 60 segundos, sujeita aos limites e às opções do plano Vercel. Não é um servidor persistente: instâncias podem ser suspensas ou reiniciadas, tarefas em segundo plano após a resposta podem não terminar, e caches, sessões, disjuntores e limites em memória são independentes por instância. `/tmp` é efêmero e não é compartilhado; `KYDRA_DISK_CACHE=1` não oferece persistência durável. Opcionalmente, configure `UPSTASH_REDIS_REST_URL` e `UPSTASH_REDIS_REST_TOKEN` para o cache remoto já suportado, sem presumir que ele sincronize sessões ou limites. `KYDRA_WARMUP` deve permanecer desligado em serverless. Em produção, considere `KYDRA_STATUS=0`; `/status.json` é público quando habilitado.

O esquema HTTPS encaminhado pela Vercel é reconhecido para gerar links corretos. `TRUST_PROXY_HOPS` continua desativado por padrão: os limites por IP podem não identificar clientes individualmente sem uma configuração de proxy validada; só o habilite após confirmar a cadeia de proxies confiáveis, pois confiar em cabeçalhos arbitrários permite burlar limites. Os limites locais não são proteção global contra abuso; use proteção de borda apropriada. A integração Cloudflare preexistente não foi revalidada com o projeto importado.

Aplicação Flask para o protocolo Stremio, com página de instalação, manifest, metadados e endpoints de streams.

## Fontes ativas

Três fontes estão registradas por padrão:

- **ZappTV**, prefixo público `zeus:` e nome público exato **`⚡Zeus⚡`**.
- **CarnavalFlicks**, prefixo público `atena:` e nome público exato **`🦉Atena🦉`**.
- **FilmoQuiz**, prefixo público `poseidon:` e nome público exato **`🌊Poseidon🌊`**.

O manifest anuncia `movie`, `series`, os recursos `meta` e `stream`, e os prefixos IMDb (`tt`) e das fontes que têm IDs próprios. Os prefixos antigos `zapptv:` e `carnavalflicks:` continuam aceitos nas rotas para links existentes, mas não são anunciados. O provedor Hades foi removido; IDs `hades:` antigos não são mais atendidos. IDs internos dos provedores nunca são tratados como IDs IMDb. A correspondência de IMDb usa títulos conhecidos, tipo e temporada; no CarnavalFlicks, `publishTime` é apenas um sinal auxiliar porque pode representar a entrada no catálogo, não a estreia.

ZappTV e CarnavalFlicks retornam URLs HTTP(S) realmente entregues pelas respectivas APIs. A ZappTV devolve uma lista de faixas sem parâmetro de resolução no endpoint de playback; o addon preserva URLs válidas, prioriza 1080p e mantém 720p. Flags VIP/login não descartam uma URL que a API efetivamente entregou à sessão, mas previews e URLs vazias/inválidas continuam excluídos. CarnavalFlicks tenta `resolution=3` (1080p) mesmo quando o metadado de qualidade indica um tier premium; só retorna essa faixa se `getVideo2` fornecer uma URL válida, não expirada e sem negação explícita. Também mantém `resolution=2` (720p) como fallback. Playback negado, preview, bloqueio, expiração e URLs inválidas são rejeitados.

O **FilmoQuiz** (`🌊Poseidon🌊`) usa a API do aplicativo FilmoQuiz (kit de integração 1.0.0): sessão de convidado em `/comm/init`, busca em `/SearchV2` e detalhe em `/Detail`. A API só conhece IDs internos (`vod_id`), então um pedido IMDb é resolvido por título (principal, original e alternativos) + ano + temporada, com confirmação no `/Detail` antes de publicar qualquer stream; `poseidon:<vod_id>` vai direto ao detalhe. O catálogo nomeia cada temporada como um título próprio (`Série - Temporada 2`) e o episódio vem da posição em `vod_collection` (0-based, pois o campo `collection` pode não ser contíguo). A URL de reprodução é sempre `down_url` + resolução + `/hls/index.m3u8`, uma faixa por resolução efetivamente listada no detalhe, e só URLs HTTP(S) válidas são aceitas. `/meta` usa o `/Detail` (com o que já foi visto no `/stream` como fallback) para montar a ficha de séries. Prévia, anúncio, VIP e DRM não são contornados, nenhum ID interno vira IMDb e o addon não envia telemetria de reprodução.

#### Como o Poseidon "puxa" de verdade

O caminho de reprodução tem três pré-requisitos, e cada um tem um jeito de faltar:

1. **Sessão** — `/SearchV2` e `/Detail` exigem `token`. A primeira chamada autenticada do processo sai sem token, recebe `10002` e o cliente abre a sessão em `/comm/init` sozinho (uma vez por renovação, sem laço). `KYDRA_WARMUP=1` já deixa a sessão pronta no boot.
2. **Título** — sem `name` nos metadados (Cinemeta fora, sem `TMDB_API_KEY`) não existe como confirmar o vínculo IMDb. O addon responde vazio e registra o motivo em `/status.json` → `sources[].last.reason`; **não** chuta o `vod_id` do pedido.
3. **Um ID que o addon conheça** — `poseidon:<vod_id>` sempre funciona. Para o usuário chegar nele sem depender de metadados, ligue `KYDRA_CATALOGS=1` (serve `/catalog/.../kydra-search/search=...`) e `KYDRA_ANNOUNCE_CATALOGS=1` (anuncia o catálogo no manifest). O Blueprint `render.yaml` liga os dois.

Com o catálogo ligado, o caminho no Stremio é: buscar pelo nome → abrir a ficha → escolher a faixa. Sem ele, o Poseidon só responde a pedidos `tt` cuja correspondência por título confirme no `/Detail`.

O transporte segue o kit à risca: 17 cabeçalhos assinados em minúsculas **na ordem do fio** (não só no dicionário do `Request`), `content-type` presente e por último, `sign` em hex maiúsculo e a assinatura do corpo sobre os valores crus. O `device-id` do kit é público (está no código), então o addon deriva um identificador próprio quando `FILMOQUIZ_DEVICE_ID` não é configurado — dois deploys não dividem a mesma sessão de convidado.

A rota de reprodução está ativa por padrão; a fonte P2P RedeTorrent que antes usava o nome `🌊Poseidon🌊` foi removida do registro, e o adaptador não faz mais parte do código. A antiga pausa global e as variáveis `KYDRA_PLAYBACK_PAUSED` / `KYDRA_PLAYBACK_PAUSE_MESSAGE` foram removidas.

Catálogos próprios de busca ficam habilitados por padrão (`KYDRA_CATALOGS=1` / `KYDRA_ANNOUNCE_CATALOGS=1`) e podem ser desligados por ambiente. A página inicial e `GET /status.json` mostram a quantidade de fontes configuradas; isso indica configuração, não garante a disponibilidade do serviço externo. Para reduzir a espera quando uma API está lenta, a rota IMDb limita a espera inicial por metadados a 1 s, devolve a primeira resolução útil (com até 0,75 s de margem para as demais) e deixa tarefas pendentes concluírem em background; as sondas de status também rodam em paralelo com um prazo total compartilhado.

### Chaves e disponibilidade

Cada fonte expõe uma checagem barata de disponibilidade (`probe`): a ZappTV abre sessão de convidado e faz uma busca neutra, a CarnavalFlicks pega a `securityKey` e busca, e o FilmoQuiz abre sessão e faz uma busca neutra. O resultado aparece em `GET /status/sources.json` (`available`, `detail`, `checked_ms`), no `source_health` de `GET /status.json` e no log do boot quando `KYDRA_WARMUP=1`. A sonda é medida no máximo a cada 20 s, tem prazo de 6 s e nunca devolve token.

As chaves ficam no **Environment do painel do Render** (nada de valor no repositório). O addon lê o ambiente de forma tolerante ao nome digitado:

- **TMDB** — aceita `TMDB_API_KEY` ou qualquer variável com `TMDB` + `KEY`/`CHAVE`/`TOKEN`. Enriquece os metadados IMDb com títulos alternativos para a busca nas fontes.
- **CarnavalFlicks** — aceita `CARNAVAL_SECURITY_KEY`/`CARNAVALFLICKS_SECURITY_KEY`; quando a chave configurada decifra, ela substitui a requisição remota de `securityKey`.

O FilmoQuiz não usa chave de API configurável: a assinatura e a credencial de convidado são as do aplicativo (kit 1.0.0). Opcionalmente, `FILMOQUIZ_HOST`/`POSEIDON_HOST` troca o domínio principal e `FILMOQUIZ_DEVICE_ID`/`POSEIDON_DEVICE_ID` fixa o `device-id` da sessão — recomenda-se fixar em produção para manter a mesma sessão entre reinícios do disco efêmero.

`GET /status.json` mostra, em `keys`, **qual variável** foi encontrada para cada uma (`configured` + `variable`) — nunca o valor. É a forma de confirmar que a variável do painel chegou ao processo.

## Executar localmente

Requer Python 3.12 ou superior.

```sh
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m flask --app wsgi run --host 0.0.0.0 --port 5000
```

Abra `http://localhost:5000`. O endereço do manifest é `/manifest.json`; addons remotos no Stremio normalmente precisam de HTTPS.

## Render

1. Conecte o repositório ao Render e crie um Blueprint usando `render.yaml`.
2. Após o deploy, confira `/health` e `/manifest.json` na URL HTTPS do serviço. Para diagnóstico temporário, defina `KYDRA_STATUS=1` e consulte `/status.json`.
3. O Blueprint mantém `KYDRA_WARMUP=0` para evitar chamadas externas no boot. `KYDRA_WARMUP=1` aquece Cinemeta e as fontes, mas gera tráfego adicional.
4. `KYDRA_DISK_CACHE=1` habilita o cache SQLite local configurado no Blueprint. O disco do plano gratuito é efêmero.
5. O Blueprint usa Gunicorn com um worker e 16 threads. `PORT` e `TRUST_PROXY_HOPS` são configurados pela plataforma/Blueprint. O número de proxies confiáveis deve corresponder à implantação; não aceite cabeçalhos encaminhados diretamente de clientes, ou os limites por IP poderão ser burlados.

O plano gratuito pode suspender o serviço após inatividade; a primeira requisição após a suspensão pode demorar por causa da plataforma.

### Banda de saída e proteção

A banda de saída do Render inclui respostas HTTP do addon e dados enviados pelo serviço à internet; mesmo com os vídeos servidos diretamente pelas fontes, ela não é zero. O Blueprint desativa sondas de boot e os endpoints de diagnóstico (inclusive `force=1`), aplica limites por IP e globais às rotas do addon e mantém o cache de metadados/catálogos. A página, o manifest e os metadados válidos usam ETag e gzip quando aceito; os arquivos estáticos têm cache de um dia. Imagens grandes não usadas foram removidas. `/`, `/manifest.json` e `/static/` também têm limite próprio: 90 por IP e 300 no total por minuto, configuráveis por `KYDRA_PUBLIC_RATE_LIMIT` e `KYDRA_PUBLIC_GLOBAL_RATE_LIMIT`. `/health` fica fora desses limites. Para investigar fontes, habilite `KYDRA_STATUS=1` apenas enquanto necessário: consultas ao status podem fazer chamadas aos provedores.

**Limites para usuários:** em cada janela móvel de 60 segundos, por IP, são permitidas 12 consultas a `/stream/` e 45 a `/meta/` e `/catalog/` juntas. No total, as três rotas aceitam até 480 por minuto por processo em condições normais, caindo para 240 quando a aplicação detecta saturação. O excesso recebe HTTP 429 com `Retry-After` e não inicia trabalho nas fontes. `/health` não é limitado. IPs compartilhados (por exemplo, pessoas na mesma rede ou operadora) compartilham o limite: caso haja bloqueio de uso legítimo, ajuste `KYDRA_STREAM_RATE_LIMIT` e `KYDRA_METADATA_RATE_LIMIT` no painel. Os limites globais são ajustáveis por `GLOBAL_RATE_LIMIT_IDLE` e `KYDRA_GLOBAL_RATE_LIMIT`, respectivamente. Estes valores são ponto de partida, não capacidade medida ou garantia de estabilidade; acompanhe 429, 503 e latência antes de alterá-los.

Buscas de catálogo reutilizam dados de cada fonte por 3 minutos em memória (`KYDRA_CATALOG_TTL`, limitado de 30 a 3600 segundos). Com cache em disco habilitado, resultados persistidos podem ser reutilizados por até 6 horas, portanto o catálogo pode demorar a refletir mudanças. A busca em andamento é compartilhada, mas URLs de reprodução continuam sem cache de resposta, pois podem expirar ou conter credenciais. Pedidos com `HEAD` para recursos caros não acionam as fontes.

Essas medidas **reduzem** o tráfego, mas não impõem nem garantem ficar abaixo da franquia mensal: os limites são locais ao processo, reiniciam no deploy e não medem todos os bytes de rede ou vários serviços/instâncias. Monitore **Metrics → Outbound Bandwidth** e **Billing** no Render, configure alertas e, se necessário, proteção de borda, uma franquia maior ou menos acessos. Ativar cache externo também gera tráfego; cache SQLite do plano gratuito é efêmero. A franquia e as consequências do excesso dependem do plano e da cobrança: consulte [a documentação do Render](https://render.com/docs/outbound-bandwidth#monthly-included-bandwidth).

O addon rejeita origens de navegador não autorizadas no manifest e nas rotas de catálogo, metadados e streams. As origens reconhecidas incluem Stremio Web, Nuvio Web e localhost; aplicativos nativos sem `Origin` e webviews com `Origin: null` continuam aceitos. Se um cliente legítimo usar outra origem, acrescente-a em `KYDRA_ALLOWED_ADDON_ORIGINS`, separada por vírgulas (por exemplo, `https://cliente.exemplo`), e faça novo deploy. Isso impede leitura direta por páginas externas em navegadores comuns, **não autentica o aplicativo**: cabeçalhos podem ser forjados e clientes sem Origin são aceitos. Os provedores devolvem URLs de vídeo diretas; depois de entregues ao cliente, o Kydra não controla o uso dessas URLs em outros players. Uma restrição real de reprodução exige suporte de autenticação/vínculo no próprio provedor ou um sistema de mídia controlado por você; fazer proxy de vídeo pelo Render consumiria a franquia rapidamente.

## Rotas e controles

- `/` — status, instalação e indicação da quantidade de fontes configuradas.
- `/manifest.json` — manifest Stremio.
- `/meta/<tipo>/<id>.json` — metadados IMDb ou da fonte identificada.
- `/stream/<tipo>/<id>.json` — resolve streams da fonte configurada, sem pausa global.
- `/health` — verificação simples de disponibilidade do processo.
- `/status.json` — diagnóstico de carga, pools, caches, disjuntores e fontes configuradas. Pode ser desativado com `KYDRA_STATUS=0`.

As buscas de catálogo ficam habilitadas por padrão e podem ser desativadas por ambiente. Rotas de metadados e streams têm limites locais, respostas de streams usam `no-store` e os recursos do protocolo mantêm CORS para compatibilidade.

## Código e testes

- `app/providers/zapptv/` — adaptador ZappTV, correspondência de metadados e cliente mínimo da API.
- `app/providers/zapptv/reference/` — schema protobuf e bindings usados para decodificar as respostas da fonte.
- `app/providers/carnavalflicks/` — cliente mínimo e adaptador CarnavalFlicks; usa metadados Cinemeta/TMDB, tenta 1080p via playback e mantém 720p como fallback gratuito quando a API não libera a qualidade superior.
- `app/providers/poseidon/` — cliente FilmoQuiz (assinatura, AES-256-CBC, sessão de convidado e troca de domínio), correspondência conservadora, overlay de episódios e adaptador `🌊Poseidon🌊`.
- `app/providers/registry.py` — registro das fontes ativas.
- `app/routes.py` — manifest, metadados, busca opcional e streams.
- `app/services/` — Cinemeta, caches, controles de carga, formatação e serviços auxiliares.
- `tests/` — testes unitários com stubs/mocks; não fazem chamadas às APIs externas.
- `scripts/benchmark.py` e `scripts/overload.py` — benchmarks com fontes falsas, sem acessar provedores reais.

O cliente ZappTV cobre sessão de convidado, catálogo, detalhes, episódios e playback. O cliente CarnavalFlicks usa somente endpoints de busca, detalhe e playback de visitante; não inclui credenciais de conta, login ou criação/assinatura de URLs. O cliente FilmoQuiz assina as requisições com as chaves do kit, abre sessão de convidado e limita a superfície aos endpoints usados (`/comm/init`, `/SearchV2`, `/Detail`); o token nunca aparece em log ou status. Em todas as fontes, uma qualidade/URL só é retornada quando a própria API fornece uma URL HTTP(S) utilizável; o addon não fabrica nem assina links de mídia. O documento `docs/pesquisa-otimizacao-backend.md` permanece como registro histórico e pode citar outras integrações que não estão ativas.

### Economia de banda

O addon negocia Brotli (`br`) ou gzip com o cliente e respeita os pesos de
`Accept-Encoding`; sem suporte anunciado, envia a resposta normal. As versões
comprimidas de HTML/JSON em cache e de CSS/JavaScript são reutilizadas. Brotli
usa qualidade moderada para não sobrecarregar o processador; gzip usa nível 9
nas respostas preparadas. Respostas dinâmicas reduzem o esforço sob saturação.
`Vary` e ETags permitem revalidação sem retransmitir o conteúdo. O cliente HTTP
também solicita Brotli ou gzip dos provedores compatíveis, preservando cabeçalhos
explícitos e pedidos com `Range`. Imagens já comprimidas e streams não são
recomprimidos; URLs de streams continuam sem cache público devido à expiração
de tokens. A economia real depende dos clientes, provedores e padrão de uso;
não é possível eliminar todo o tráfego. Veja `docs/pesquisa-banda.md`.

Para investigar qual categoria está gerando respostas HTTP grandes, configure
`KYDRA_BANDWIDTH_METRICS=1` no ambiente do Render e faça um novo deploy. A cada
cinco minutos com tráfego, os logs mostram requisições, bytes de corpo estimados,
respostas 304, bytes por codificação e respostas sem tamanho conhecido por categoria (imagens,
catálogo, metadados, streams etc.). Não são registrados IPs, URLs, buscas ou
IDs. A medição é por processo e não inclui cabeçalhos, TLS, transferência sem
`Content-Length` nem tráfego iniciado pelo serviço; compare-a com o painel do
Render. Remova a variável para desligar o diagnóstico.

Respostas JSON usam UTF-8 compacto, inclusive para clientes que não negociam
compressão. Buscas completas e não vazias permitem cache **privado** por 30
segundos e revalidação por ETag; buscas parciais/vazias e links de reprodução
não são armazenados em cache HTTP. O resultado e a economia dependem do cliente
respeitar esses cabeçalhos.

Arquivos da página com hash do conteúdo usam cache longo; URLs sem hash mantêm
a política anterior. PNGs foram recomprimidos sem perda de pixels nem mudança
de formato. A pesquisa e limitações estão em `docs/pesquisa-banda.md`.
