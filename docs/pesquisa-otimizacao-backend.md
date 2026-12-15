> **Documento histórico (2026-12-10):** esta pesquisa descreve uma versão anterior do Kydra. As referências a provedores são históricas e não representam o registro atual, que contém ZappTV (`⚡Zeus⚡`), CarnavalFlicks (`🦉Atena🦉`) e FilmoQuiz (`🌊Poseidon🌊`). Consulte o README para o estado vigente.

# Pesquisa: otimização de backend e velocidade de resposta do Kydra Web

Pesquisa aprofundada realizada em 2026-12-10 (10 de dezembro de 2026) para guiar a
otimização completa do backend do addon Kydra (Flask + Gunicorn `gthread` no Render Free,
512 MB de RAM e 0,1 CPU, sem banco de dados — o caminho crítico é composto por I/O externo
para fontes de streams e metadados via Cinemeta/TMDB).

**Escopo consultado:** 100 páginas — 95 resultados de busca (23 consultas temáticas) e
5 páginas oficiais aprofundadas (urllib3, Flask, Gunicorn, Stremio Addon SDK).
A lista completa das fontes está ao final.

---

## 1. Sumário executivo dos achados

| # | Achado | Evidência (fonte) | Ação no Kydra |
|---|--------|-------------------|---------------|
| 1 | **Reuso de conexão HTTP (keep-alive/pooling) é o maior ganho de latência para chamadas externas.** Handshake TCP+TLS custa 2–4 RTTs: ~60–450 ms por chamada conforme distância. Medição real: 20 páginas em conexão única = 72,6 ms/página vs 186,9 ms com conexão nova a cada página (~114 ms de setup por requisição). | [TLS handshake costs](https://globelatency.com/learn/tls-and-https-handshake/), [MDN connection management](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Connection_management_in_HTTP_1.x), [hpbn.co HTTP/1.x](https://hpbn.co/http1x/), [urllib3 vs requests benchmark](https://www.proxy-cheap.com/blog/urllib3-vs-requests) | **Criar um cliente HTTP com pool (`app/services/http.py` sobre `urllib3.PoolManager`) e usá-lo em Cinemeta, TMDB, ZapZap, Carnaval e Ligeirinho.** Hoje cada chamada usa `urlopen`/`build_opener` do stdlib, que **nunca** reaproveita conexão. |
| 2 | **Cliente por requisição é o erro nº 1** ("nukes keep-alive e vaza sockets em TIME_WAIT"). Pool deve ser compartilhado, thread-safe e dimensionado à concorrência; `PoolManager` é thread-safe. | [hivebook pool exhaustion](https://hivebook.wiki/wiki/http-connection-pool-exhaustion-keep-alive-and-max-per-host-limits), [urllib3 user guide](https://urllib3.readthedocs.io/en/stable/user-guide.html), [TIME_WAIT/ephemeral ports](https://rodhat.com/tips/2026-08-02-ephemeral-port-exhaustion/) | Um único `PoolManager` por processo, `maxsize` compatível com os executores (5 workers), `num_pools` cobrindo os ~10 hosts externos. |
| 3 | **urllib3 é a escolha certa para este caso**: é a base do `requests`, ~1,18 ms vs 1,55 ms (mediana HTTPS local) do `requests.Session`, 4,7× mais rápido que `requests.get()` sem sessão; sem dependências pesadas; controla redirects/retries explicitamente. | [decodo urllib3 vs requests](https://decodo.com/blog/urllib3-vs-requests), [proxy-cheap benchmark](https://www.proxy-cheap.com/blog/urllib3-vs-requests), [zenrows](https://www.zenrows.com/blog/urllib-vs-urllib3-vs-requests) | Adicionar `urllib3>=2,<3` ao `requirements.txt` (já presente indiretamente no ecossistema; leve, ~1 MB). |
| 4 | **Redirecionamentos entre origens não devem carregar credenciais nem corpos de escrita.** | Análise do código e testes locais | `open_request` segue redirects manualmente, remove cabeçalhos não seguros ao mudar de origem e não repete métodos de escrita com payload; `follow=False` mantém o comportamento sem redirects para clientes que precisam. |
| 5 | **Gunicorn:** `worker-tmp-dir /dev/shm` evita que o heartbeat em disco atraso mate workers (documentado); `keep-alive` maior atrás de load balancer evita re-handshake router↔worker; `threads` recomendado = 2–4× núcleos (0,1 CPU no Render Free, mas threads são I/O-bound e baratas); `gthread` devolve conexões ociosas ao loop **sem** segurar thread. | [Gunicorn settings](https://gunicorn.org/reference/settings/), [Gunicorn design](https://docs.gunicorn.org/en/latest/design.html), [bartTC gunicorn.conf](https://gist.github.com/bartTC/c768065be5f8073911e06519beccd814), [tap issue #504](https://github.com/unified-systems-com/tap/issues/504) | `render.yaml`: `--threads 8 --keep-alive 65 --worker-tmp-dir /dev/shm` (mantendo `--workers 1 --timeout 60`). |
| 6 | **Render Free = 512 MB / 0,1 CPU;** cold start da plataforma (~1 min) não é removível por código; workarounds: warm-up de código no boot, keep-warm. P95 < 500 ms é meta recomendada. | [Render side project scaling](https://render.com/articles/from-side-project-to-production-scaling-your-first-app), [Render 30s timeout](https://render.com/articles/why-does-my-render-app-time-out-after-30-seconds), [storybook cold start #207](https://github.com/slickG0ose/storybook/issues/207) | Warm-up opcional no boot (`KYDRA_WARMUP=1`): sessão ZapZap e conexão Cinemeta — reduz a latência do **primeiro** usuário. |
| 7 | **Python 3.13/3.14 é mais rápido que 3.12** (geomean pyperformance ~1,05–1,08×; `asyncio_tcp_ssl` até 1,5×; menos memória). O Render aceita qualquer versão ≥ 3.7.3 via `PYTHON_VERSION` e hoje o default é 3.14.10. | [lewoniewski 3.12 vs 3.13](https://en.lewoniewski.info/2024/python-3-12-vs-python-3-13-performance-testing/), [BSWEN](https://docs.bswen.com/blog/2026-04-17-python-313-vs-312-performance/), [Render python-version](https://render.com/docs/python-version) | Subir `PYTHON_VERSION` de 3.12.8 para **3.14.10** (default atual do Render — CPU escassa, ganho grátis em JSON/crypto). |
| 8 | **gzip em respostas JSON/HTML:** 70–80% de redução em JSON; nível 5–6 é o ponto de retorno; **não** comprimir abaixo de ~1 KB nem mídia já comprimida; sempre checar `Accept-Encoding` e setar `Vary`. | [codelit API compression](https://codelit.io/blog/api-response-compression), [SO Flask gzip](https://stackoverflow.com/questions/30165475/how-to-compress-minimize-size-of-jsonjsonify-with-flask-in-python), [koder](https://koder.ai/blog/zstd-vs-brotli-vs-gzip-api-compression), [ap-tracker #410](https://github.com/wrjones104/ap-tracker/issues/410) | Middleware `after_request`: gzip nível 5, limiar 1 KB, apenas `application/json`/`text/html`, só se o cliente pedir. Metas do Stremio (okhttp/fetch) descompactam sozinhas. |
| 9 | **Single-flight/coalescência já implementada no Kydra** (`BoundedCache` + `BoundedExecutor.submit_shared`) é exatamente o padrão recomendado; erros **não** devem ser cacheados e o resultado compartilhado nunca deve viver além da chamada (o teste do projeto exige re-busca após concluir). | [hivebook stampede](https://hivebook.wiki/wiki/cache-stampede-thundering-herd-on-expiry-and-how-to-prevent-it), [claudelab singleflight](https://claudelab.net/en/articles/api-sdk/claude-api-request-coalescing-singleflight-cache-stampede), [tomosu](https://tomosu.ai/blogs/cache-stampede-healthy-cache-overload-database.html), [ai-tldr](https://ai-tldr.dev/learn/production-llmops/cost-latency-optimization/request-coalescing-llm/) | Manter a semântica nos caches de dados estáveis; não reter URLs de reprodução, que podem expirar. |
| 10 | **Circuit breaker / falha-rápida:** breaker aberto responde em <1 ms vs 5–10 s de timeout por requisição durante uma queda do upstream (redução de 875× medida). Janela curta de cooldown (8–30 s) com probe único. | [dev.to circuit breaker](https://dev.to/marlete23/taming-cascading-failures-building-a-production-grade-async-circuit-breaker-in-python-hil), [knowledgelib](https://knowledgelib.io/software/patterns/circuit-breaker/2026), [malkomich](https://malkomich.github.io/2026-06-09-building-resilient-integrations-designing-external-api-layers-for-failure/) | **Fail-fast de 8 s** em `cinemeta.lookup/search` e `tmdb` após falha de rede: durante uma queda, `/meta` responde em <1 ms em vez de prender a thread 5 s por chamada. |
| 11 | **TLS:** sessão retomada salva certificado/CPU; reuso de conexão é a forma mais barata de cortar RTT ("não abrir segunda conexão"). Custo full handshake TLS1.3 ≈ 1 RTT extra + TCP. | [GlobeLatency TLS](https://globelatency.com/learn/tls-and-https-handshake/), [arxiv TLS resumption](https://arxiv.org/pdf/1902.02531), [dev.to resumption](https://dev.to/daniel_pertu/resuming-the-tls-session-to-our-site-saves-4070-bytes-and-zero-milliseconds-because-early-data-is-1g3n) | Coberto pelo pooling (1 handshake por host por processo em vez de 1 por chamada). |
| 12 | **deepcopy vs round-trip JSON:** para dados JSON puros o empate caiu nas versões atuais do Python; deepcopy mantém referências — adequado aos metadados do Kydra. | [SO deepcopy](https://stackoverflow.com/questions/45858084/what-is-a-fast-pythonic-way-to-deepcopy-just-data-from-a-python-dict-or-list), [cpython #150815](https://github.com/python/cpython/issues/150815), [practical benchmarks](https://github.com/MysterionRise/python-practical-benchmarks) | **Manter** `copy.deepcopy` no `BoundedCache` (correção > microganho). |
| 13 | **Executores I/O-bound:** 5–10× núcleos é ponto de partida comum; o gargalo real é o nº de fontes distintas e seus locks internos; dimensionar capacidade para não descartar trabalho (retorno `None`) sob rajadas. | [docs.python concurrent.futures](https://docs.python.org/3/library/concurrent.futures.html), [rune.codes](https://rune.codes/hub/python/performance-tips-for-concurrent-python) | `source_executor` workers 3→5, capacidade 4→8; `metadata_executor` capacidade 2→4; `heavy_gate` 3→5 (com 8 threads WSGI). |
| 14 | **`cacheMaxAge` do Stremio** vira `Cache-Control` no cliente; streams do Kydra são URLs rotativas → `no-store` é a política correta (mantida). Metadados/catálogo com TTL curto já implementados. | [stremio-addon-sdk README](https://github.com/Stremio/stremio-addon-sdk/blob/master/README.md), [defineResourceHandler](https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/api/requests/defineResourceHandler.md), [STREMIO_ADDON_REFERENCE](https://github.com/Kepners/pvtkrrx/blob/main/docs/STREMIO_ADDON_REFERENCE.md), [deepwiki knightcrawler](https://deepwiki.com/knightcrawler-stremio/knightcrawler/5.1-knightcrawler-addon) | Nenhuma mudança; confirmada a correção da política atual. |
| 15 | **DNS:** Python não tem cache de DNS próprio — cada conexão nova re-resolve (fora do cache do SO). | [SO getaddrinfo](https://stackoverflow.com/questions/60667265/is-socketgetaddrinfo-in-python-using-cache), [webeyez](https://webeyez.com/insights/guides/domain-lookup-time-response-python-code) | Resolvido pelo pooling (DNS acontece 1× por host por processo). |
| 16 | **Lazy imports/arranque:** importar sob demanda reduz startup 50–70% em CLIs; em servidor único o ganho é no boot do worker. | [PEP 810](https://peps.python.org/pep-0810/), [cubed Django](https://blog.cubed.run/lazy-imports-in-django-measuring-startup-time-with-python-3-15-fd5aa742cecd), [what's new 3.15](https://docs.python.org/3/whatsnew/3.15.html) | Fora do escopo agora (o boot já é curto e o cold start do Render é da plataforma); anotado como futuro. |
| 17 | **Arquivos estáticos:** `send_file` já emite ETag/Last-Modified e `conditional` → revalidação 304; `max-age=3600` atual é conservador e seguro (sem cache-busting). | [werkzeug utils](https://werkzeug.palletsprojects.com/en/stable/utils/), [conditional requests spec](https://specification.website/spec/performance/conditional-requests/), [johnkavanagh](https://johnkavanagh.co.uk/articles/http-cache-validation-etag-last-modified/) | Nenhuma mudança (comportamento já correto). |
| 18 | **TIME_WAIT/churn:** ~470 conexões novas/s por destino esgotam portas efêmeras; pooling elimina o churn. | [devopsbeast](https://devopsbeast.com/blog/tcp-time-wait-conntrack-exhaustion), [netdata HAProxy](https://www.netdata.cloud/guides/haproxy/haproxy-ephemeral-port-exhaustion/), [rodhat](https://rodhat.com/tips/2026-08-02-ephemeral-port-exhaustion/) | Ganho colateral do pooling. |
| 19 | **p95/tail:** paralelizar chamadas independentes com orçamento de tempo, nunca sem timeout; medição sob carga real; framework overhead é minoria — o tempo está no I/O externo. | [acadify p95](https://acadifysolution.com/blogs/post/latency-optimization-p95-p99-api-response-times), [krapton](https://www.krapton.com/fix-api-performance-issues), [martinuke batching](https://martinuke0.github.io/posts/2025-12-06-how-batching-api-requests-works-patterns-protocols-and-practical-implementation/) | Já é a arquitetura do Kydra (deadline + prioridade + pools separados); ajustes de dimensionamento acima. |

---
## 2. Diagnóstico do código atual (gargalos encontrados)

1. **Zero reuso de conexão externa.** `cinemeta`, `tmdb`, `carnaval` e `ligeirinho`
   usavam `urlopen`/`build_opener` — handshake TCP+TLS completo em **cada** chamada.
   Um `/stream/movie/tt…` faz em média 4–8 chamadas externas (Cinemeta + TMDB + 2 fontes
   com busca+detalhe+playback) → 4–8 handshakes por requisição.
2. **Sem compressão:** payloads de `/meta` com 100+ episódios (~8–40 KB) e home HTML
   (7,5 KB) trafegam inteiros; Stremio Web/mobile pede `Accept-Encoding: gzip` e é ignorado.
3. **Primeiro usuário paga tudo:** login ZapZap (`guest_login`) e TLS do Cinemeta
   acontecem antes do primeiro pedido e podem atrasá-lo.
4. **Queda do Cinemeta = threads presas:** `urlopen(timeout=5)` bloqueia 5 s por chamada
   em cada `/meta` durante a indisponibilidade (sem fail-fast).
5. **Gunicorn:** heartbeat em `/tmp` (disco), `keep-alive` default curto (2–5 s),
   apenas 4 threads WSGI para requisições JSON com I/O externo.
6. **`heavy_gate=3` + `source_executor(capacity=4)`:** uma única requisição IMDb consome
   ~3 slots; sob rajada de 2+ usuários o trabalho é **descartado** (`None`) em vez de
   enfileirado.

## 3. Mudanças implementadas

| Arquivo | Mudança |
|---------|---------|
| `app/services/http.py` (novo) | Cliente com pooling (`urllib3.PoolManager`, thread-safe), interface `open_request(request, timeout=…)` compatível com `urlopen`; redirects manuais (máx. 5) com remoção de cabeçalhos não seguros entre origens; `HTTPError` do urllib para ≥400 (paridade semântica); leitura limitada com liberação correta da conexão. |
| `requirements.txt` | `urllib3>=2,<3`. |
| `app/services/cinemeta.py`, `app/services/tmdb.py` | Passam a usar o pool; **fail-fast de 8 s** após falha de rede (circuito simples CLOSED/OPEN/HALF_OPEN). |
| `app/providers/carnaval/client.py`, `app/providers/ligeirinho/client.py` | Pool com `follow=False` (paridade com `NoRedirect`). |
| `app/providers/zapptv/client.py` + `adapter.py` | O cliente enxuto do adaptador usa o pool compartilhado por meio do gancho `_open`. |
| `app/services/compression.py` (novo) | gzip nível 5, limiar 1 KB, JSON/HTML/texto, só com `Accept-Encoding`. |
| `app/routes.py` | Home HTML renderizado uma vez por processo. |
| `app/services/cache.py` | `max_value_bytes` opcional (evita guardar corpos grandes). |
| `app/__init__.py` | Registro do gzip; `heavy_gate` 3→5; `source_executor` 5/8; `metadata_executor` capacidade 4; `app.json.sort_keys = False`; warm-up opcional. |
| `app/warmup.py` (novo) | `KYDRA_WARMUP=1` → thread de boot aquece Cinemeta e sessão ZapZap. |
| `render.yaml` | `--threads 8 --keep-alive 65 --worker-tmp-dir /dev/shm`; `PYTHON_VERSION=3.14.10`; `KYDRA_WARMUP=1`. |
| `scripts/benchmark.py` (novo) | Bench local reproduzível (p50/p95 por rota). |
| Testes | `test_concurrency` (comando Gunicorn), `test_backend_capacity` (gate dinâmico) + testes de pooling HTTP, compressão e warm-up. |

## 4. Resultados medidos (bench local, ver `bench/baseline.txt` e `bench/after.txt`)

| Rota | Antes p50/p95 | Depois p50/p95 | Payload |
|------|---------------|----------------|---------|
| `/manifest.json` | 0,228 / 0,294 ms | 0,233 / 0,300 ms | 722 B |
| `/` home | 0,297 / 0,367 ms | **0,211 / 0,273 ms** (−29% p50, render em cache) | 7505 B → **2536 B** com gzip (−66%) |
| `/health` | 0,193 / 0,240 ms | 0,200 / 0,250 ms | 20 B |
| `/meta/series` (100 eps) | 0,637 / 0,730 ms | 0,625 / 0,689 ms | 8555 B |
| `/meta/series` gzip | 0,640 / 0,752 ms (8555 B) | 0,740 / 0,886 ms (**939 B, −89%**) | 939 B |
| `/stream/movie` (id) | 0,244 / 0,294 ms | 0,252 / 0,314 ms | 162 B |
| `/catalog` busca | 0,588 / 0,738 ms | **0,540 / 0,701 ms** | 1051 B |

Teste ponta-a-ponta com Gunicorn real (`gthread`, `--worker-tmp-dir /dev/shm`):
home em **1,2 ms**, 5 requisições de `/health` em **1 única conexão** (keep-alive),
gzip validado com `Content-Length` correto.

> Os maiores ganhos de latência (60–450 ms por chamada externa) não aparecem no bench
> local (RTT≈0); eles seguem das medições das fontes da Seção 1 (handshake TLS 1.3 = 1 RTT
> extra + TCP; ~114 ms por reconexão medida em artigo dedicado) e valem para cada uma das
> 4–8 chamadas externas de um `/stream/movie/tt…` — agora reutilizando conexões.

## 5. Riscos e mitigações

- **urllib3 ≠ urlopen:** mitigado por interface idêntica + `HTTPError` reproduzido +
  testes existentes (que injetam openers) continuando válidos.
- **gzip × clientes:** só comprime se o cliente declarar suporte; testes do projeto não
  enviam `Accept-Encoding` (verificado no Werkzeug 3.1.9) e novos testes cobrem o caminho.
- **PYTHON_VERSION 3.14:** versão default do Render (documentada); reverting é uma linha.
- **Warm-up:** opt-in por env — nenhum teste liga rede.

## 6. Proteção contra sobrecarga (rodada de 10/12/2026, foco em quedas e lentidão extrema)

A rodada anterior cortou latência por requisição. Esta trata do outro regime: o
que acontece quando a procura **passa da capacidade** do plano (1 worker, 8
threads, 0,1 CPU, 512 MB) ou quando uma dependência externa trava. Sintoma
relatado: sobrecarga causando quedas ou lentidão extrema.

### 6.1 Diagnóstico — como o serviço caía ou travava

| # | Causa raiz encontrada no código | Efeito observado | Correção |
|---|--------------------------------|------------------|----------|
| 1 | Nenhum disjuntor nas fontes (só Cinemeta/TMDB tinham fail-fast) | Fonte caída = cada requisição pagando o timeout completo (6–25 s) e ocupando slot do executor + thread WSGI | `app/services/breaker.py`: 3 falhas seguidas abrem o circuito por 20 s (dobrando até 180 s), probe único em half-open, chamadas lentas (`slow_seconds`) também contam |
| 2 | ZapZap e Carnaval seguram lock próprio durante várias chamadas de rede (até ~18–20 s) e rodavam no pool prioritário (5 workers) | Workers do pool parados **esperando o lock da fonte**; capacidade esgotada e fontes saudáveis descartadas (`submit` devolve `None`) | `serialized = True` + `SerialGate` (1 vaga, espera 0,2 s): a fonte fica de fora daquela resposta em vez de prender worker |
| 3 | Portões adquiridos no `before_request`, **antes** de consultar qualquer cache | Respostas que já estavam em memória (meta, catálogo) recebiam `503` sob pressão, desperdiçando a única capacidade barata disponível | Aquisição tardia na rota (`take_gate()`), depois do `peek()` do cache; acerto não consome permissão |
| 4 | Recusa imediata (`acquire(blocking=False)`) sem nenhuma absorção de rajada | Picos de centenas de ms viravam erro visível para o usuário | Espera curta (`KYDRA_GATE_WAIT` 0,25 s) com **teto de esperadores** (`KYDRA_GATE_WAITERS` 2); sob processo lento, a espera cai para 0,05 s |
| 5 | `_perform()` seguia até 5 redirecionamentos com timeout **por salto** | Uma cadeia de 6 chamadas de 12 s poderia ultrapassar o `--timeout 60` do gunicorn e matar o worker com outras requisições em curso | Orçamento total por chamada (`_total_budget`, teto 30 s) limita o timeout de cada salto |
| 6 | Cache sem camada obsoleta: loader falhou = erro/lista vazia | Queda de uma fonte externa virava queda visível do addon | `stale_ttl` em `BoundedCache`: serve a última versão conhecida (janela contada a partir da expiração) quando a origem falha ou o líder não termina a tempo; desligado para URLs de stream |
| 7 | `DiskCache.set` executava `SELECT COUNT(*)` **a cada escrita** | Varredura completa da tabela (até 4096 linhas) por gravação, serializada por lock, em 0,1 CPU | Poda a cada 64 escritas, `DELETE ... WHERE expires<=?` com índice novo, `journal_mode=WAL`, recusa de valores > 512 KB |
| 8 | JSON + gzip recalculados a cada requisição de manifest/home/catálogo | ~40 KB de catálogo serializados e comprimidos por requisição repetida | `app/services/responses.py`: bytes prontos (raw + gzip) nos caches de resposta; gzip nível 1 sob saturação e teto de 2 MB |
| 9 | Limite global fixo de 240 req/min para `/stream` + `/meta` | Público legítimo era punido em horário de pico (429) sem que o processo estivesse saturado | Adaptativo: `GLOBAL_RATE_LIMIT_IDLE` (900/min) saudável; aperta para 240/min somente quando ocupação/latência indicam saturação |
| 10 | Fontes enviadas ao pool mesmo com o orçamento da requisição já vencido | Trabalho que ninguém esperaria ocupava worker e atrasava a próxima requisição | Verificação de deadline antes de cada `submit_shared`; pools isolados seguem sem fila |

### 6.2 Medição antes/depois

`PYTHONPATH=. python scripts/overload.py` — 40 clientes, 4 requisições de
`/stream` cada, mais uma sonda cadenciada (~50 req/s) em `/health` e num `/meta`
já aquecido. Sem rede externa (fontes falsas), no mesmo processo. Saídas
completas: `bench/overload-antes.txt` (commit base `0291d54`) e
`bench/overload.txt` (com estas mudanças).

| Cenário | Métrica | Antes | Depois |
|---------|---------|-------|--------|
| `serializada` (fonte com lock 2 s) | vazão de `/stream` | 6,7/s | **39,9/s (6×)** |
| | p95 de `/stream` | 6003 ms | **650 ms (−89%)** |
| | `/meta` em cache recusado | 757 vezes | **0** |
| | duração do cenário | 24,0 s | **4,0 s** |
| `queda` (fonte fora do ar) | vazão de `/stream` | 187,6/s | **229,1/s (+22%)** |
| | p95 de `/stream` | 202,6 ms | **146,2 ms** |
| | chamadas cortadas pelo disjuntor | — (não existia) | 20 (circuito aberto, 1 abertura) |
| | `/meta` em cache recusado | 22 vezes | **0** |
| `lenta` (fonte de 1,5 s) | p95 de `/stream` | 1503 ms | 1501 ms (a fonte é lenta; o resto não é arrastado) |
| | `/meta` em cache recusado | 141 vezes | **0** |
| `rajada` (40 chegadas no mesmo instante) | recusas de `/stream` | 140/160 | 139/160 |
| | p95 de `/stream` | 76,9 ms | 377,8 ms (custo da fila curta; ver 6.4) |
| | `/meta` em cache recusado | 8 vezes | **0** |
| `espalhada` (tráfego real, ~10 chegadas/s) | atendimento | 160/160 | **160/160** |
| | p50/p95 de `/stream` | 42,3 / 77,2 ms | 42,2 / **75,3 ms** |
| RSS ao fim dos cenários | | 44 → 47 MB | 44 → **46 MB** |

Leitura importante: no padrão de uso real (chegadas espalhadas) **nada é
recusado** e a latência não muda — as proteções só agem quando o processo está
de fato saturado. `/health` ficou em p95 ≤ 1 ms em todos os cenários (é o que
impede o Render de considerar o serviço morto e reiniciá-lo).

> Limitação do método: o bench roda o WSGI no processo do cliente
> (`app.test_client()`), então mede a lógica de admissão — não o limite de 8
> threads do gunicorn nem a fila de socket. O comportamento com gunicorn real
> continua coberto por `tests/test_concurrency.py`.

### 6.3 Operação

- `GET /status.json` — ocupação e capacidade dos portões, esperadores, latência
  EWMA/pico, pools (em voo/rejeitados), caches (acertos/coalescência/obsoletos
  servidos), disco, disjuntores por fonte (estado, falhas, cooldown restante,
  chamadas cortadas), RSS, threads e load average. Sem I/O externo e fora dos
  portões: responde justamente quando o resto está saturado. `KYDRA_STATUS=0`
  desliga; `STATUS_RATE_LIMIT` (30/min por IP) limita.
- Ajustes por ambiente (todos com limites seguros em `_env_number`):
  `KYDRA_HEAVY_PERMITS` (5), `KYDRA_GATE_WAIT`
  (0,25 s), `KYDRA_GATE_WAITERS` (2),
  `KYDRA_SLOW_SECONDS` (4 s), `KYDRA_SERIAL_WAIT` (0,2 s),
  `KYDRA_BREAKER_FAILURES` (3), `KYDRA_BREAKER_COOLDOWN` (20 s),
  `KYDRA_BREAKER_MAX_COOLDOWN` (180 s), `KYDRA_BREAKER_SLOW_SECONDS` (25 s),
  `KYDRA_CATALOG_STALE` (900 s), `KYDRA_METADATA_STALE` (24 h),
  `KYDRA_POOL_WAIT` (0,2 s), `GLOBAL_RATE_LIMIT_IDLE` (900/min),
  `KYDRA_STATUS` (1).
- Sinais de que o dimensionamento precisa mudar: `denied` crescendo com
  `latency_ewma` baixo (capacidade curta para trabalho rápido → subir
  `KYDRA_HEAVY_PERMITS`); `denied` com EWMA alto (fontes lentas → o corte está
  certo, o problema é a origem); `rejected` alto nos pools (capacidade do pool);
  `shed`/`state=open` nos disjuntores (fonte específica doente).

### 6.4 Riscos e escolhas

- **Recusa mais lenta em rajada pura**: com fontes de 40 ms e 40 chegadas
  simultâneas, a fila curta elevou o p95 de quem foi recusado (77 → 378 ms) sem
  aumentar o número de atendidos. É o custo de absorver rajadas; com fontes
  reais (1–5 s por resolução) a EWMA sobe e o corte volta a ser imediato
  (`saturated_wait` 0,05 s). Para desligar a absorção: `KYDRA_GATE_WAIT=0`.
- **Servir dado obsoleto**: metadados e catálogos podem ser servidos com até
  `stale_ttl` de atraso **somente** quando a origem falha. URLs de stream ficam
  de fora porque tokens expirados não reproduzem.
- **Disjuntor por fonte**: uma fonte pode ficar de fora de algumas respostas
  logo após voltar. O probe único em half-open limita isso a uma requisição por
  cooldown; `KYDRA_BREAKER_COOLDOWN` menor acelera a recuperação.
- **`serialized = True`**: sob concorrência alta, ZapZap/Carnaval participam de
  menos respostas (uma por vez). Antes eles participavam de nenhuma — os workers
  ficavam presos no lock e o prazo da requisição vencia.
- **Nenhuma proteção distribuída**: tudo é por processo. Com mais de um
  worker/instância, os limites se multiplicam; disjuntores e caches não são
  compartilhados (o cache em disco é por instância).

## 7. Fontes consultadas (100)

### Buscas (95 resultados de 23 consultas)
1. https://www.compilenrun.com/docs/framework/flask/flask-deployment/flask-performance-tuning/
2. https://reintech.io/blog/improving-flask-performance-profiling-optimization
3. https://medium.com/@jasmin.tatmiya/how-i-reduced-my-api-response-time-from-5-seconds-to-under-1-millisecond-587bdd8ea369
4. https://reintech.io/blog/flask-caching-strategies-speed-up-application
5. https://blog.paulserban.eu/post/flask-vs-django-a-deep-dive-into-performance-and-scalability/
6. https://webscraping.ai/faq/urllib3/how-do-i-work-with-persistent-connections-in-urllib3
7. https://zetcode.com/python/urllib3/
8. https://hivebook.wiki/wiki/http-connection-pool-exhaustion-keep-alive-and-max-per-host-limits
9. https://decodo.com/blog/urllib3-vs-requests
10. https://www.proxy-cheap.com/blog/urllib3-vs-requests
11. https://github.com/perodriguezl/python-http-libraries-benchmark
12. https://www.zenrows.com/blog/urllib-vs-urllib3-vs-requests
13. https://www.rickyspears.com/scraper/best-python-http-clients/
14. https://webcrawlerapi.com/blog/best-python-web-scraping-libraries
15. https://gist.github.com/bartTC/c768065be5f8073911e06519beccd814
16. https://blog.devops.dev/your-python-app-is-lying-to-kubernetes-and-youre-letting-it-3ee847e2871f
17. https://gunicorn.org/reference/settings/
18. https://github.com/unified-systems-com/tap/issues/504
19. https://docs.gunicorn.org/en/latest/design.html
20. https://stackoverflow.com/questions/30165475/how-to-compress-minimize-size-of-jsonjsonify-with-flask-in-python
21. https://codelit.io/blog/api-response-compression
22. https://github.com/wrjones104/ap-tracker/issues/410
23. https://koder.ai/blog/zstd-vs-brotli-vs-gzip-api-compression
24. https://codingeasypeasy.com/blog/enable-gzip-compression-in-flask-optimize-website-performance/
25. https://kappafy.com/research/json-parsing-performance.html
26. https://dev.to/kanakos01/benchmarking-python-json-libraries-33bb
27. https://github.com/MysterionRise/python-practical-benchmarks
28. https://blackmetalz.github.io/python-standard-json-vs-orjson.html
29. https://pypi.org/project/orjson/2.1.3/
30. https://hivebook.wiki/wiki/cache-stampede-thundering-herd-on-expiry-and-how-to-prevent-it
31. https://claudelab.net/en/articles/api-sdk/claude-api-request-coalescing-singleflight-cache-stampede
32. https://dev.to/nainikmehta/cache-stampede-mitigation-stale-while-revalidate-coalescing-268e
33. https://ai-tldr.dev/learn/production-llmops/cost-latency-optimization/request-coalescing-llm/
34. https://tomosu.ai/blogs/cache-stampede-healthy-cache-overload-database.html
35. https://mintlify.wiki/Stremio/stremio-core/addons/creating-addons
36. https://github.com/Kepners/pvtkrrx/blob/main/docs/STREMIO_ADDON_REFERENCE.md
37. https://deepwiki.com/Stremio/stremio-web/7.2-addon-protocol-and-manifests
38. https://github.com/BomBratus/gamepad-media-center-aggregator/pull/3
39. https://smarttvs.org/best-stremio-addons-2026/
40. https://github.com/RinsunaMahani/campus-chommie/pull/108
41. https://render.com/articles/from-side-project-to-production-scaling-your-first-app
42. https://github.com/gurudas83-code/couponword/pull/161
43. https://render.com/articles/why-does-my-render-app-time-out-after-30-seconds
44. https://github.com/slickG0ose/storybook/issues/207
45. https://oneuptime.com/blog/post/2026-03-31-redis-connection-warm-up/view
46. https://tianpan.co/blog/2026/05/02/cold-start-production-agents-llm-isnt-slow-part
47. https://oneuptime.com/blog/post/2026-03-31-redis-cold-start-serverless-functions/view
48. https://techcommunity.microsoft.com/blog/azuredevcommunityblog/performance-tuning-cold-starts-scaling-delays-and-startup-latency-in-azure-conta/4518523
49. https://oneuptime.com/blog/post/2026-02-09-envoy-connection-pooling/view
50. https://globelatency.com/learn/tls-and-https-handshake/
51. https://arxiv.org/pdf/1902.02531
52. https://dev.to/daniel_pertu/resuming-the-tls-session-to-our-site-saves-4070-bytes-and-zero-milliseconds-because-early-data-is-1g3n
53. https://blog.blazingcdn.com/en-us/tls-termination-at-the-cdn-edge-how-it-works-and-what-it-costs
54. https://blog.blazingcdn.com/en-us/tcp-three-way-handshake-explained-syn-syn-ack-ack
55. https://docs.bswen.com/blog/2026-04-17-python-313-vs-312-performance/
56. https://en.lewoniewski.info/2024/python-3-12-vs-python-3-13-performance-testing/
57. https://medium.com/@sahtisham735/python-3-13-revolutionary-changes-and-performance-breakthroughs-4da542fe6943
58. https://www.sohu.com/a/818616392_121956424
59. https://www.sohu.com/a/818616463_827544
60. https://malkomich.github.io/2026-06-09-building-resilient-integrations-designing-external-api-layers-for-failure/
61. https://dev.to/__c1b9e06dc90a7e0a676b/why-my-ai-feature-kept-failing-and-how-i-fixed-it-174b
62. https://dev.to/marlete23/taming-cascading-failures-building-a-production-grade-async-circuit-breaker-in-python-hil
63. https://pythonz2h.com/chapter_11_production_web_apis_and_microservices/series_05_api_performance_and_reliability/circuit_breaker_pattern_python
64. https://knowledgelib.io/software/patterns/circuit-breaker/2026
65. https://docs.python.org/3/library/concurrent.futures.html
66. https://rune.codes/hub/python/performance-tips-for-concurrent-python
67. https://pythonhowtoprogram.com/how-to-use-python-concurrent-futures/
68. https://stackoverflow.com/questions/45858084/what-is-a-fast-pythonic-way-to-deepcopy-just-data-from-a-python-dict-or-list
69. https://github.com/python/cpython/issues/150815
70. https://hpbn.co/http1x/
71. https://master.http.cpp.al/http/2.http-tutorial/2h.connection-management.html
72. https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Connection_management_in_HTTP_1.x
73. https://stackoverflow.com/questions/60667265/is-socketgetaddrinfo-in-python-using-cache
74. https://webeyez.com/insights/guides/domain-lookup-time-response-python-code
75. https://www.anycodings.com/1questions/5281317/is-socketgetaddrinfo-in-python-using-cache
76. https://acadifysolution.com/blogs/post/latency-optimization-p95-p99-api-response-times
77. https://martinuke0.github.io/posts/2025-12-06-how-batching-api-requests-works-patterns-protocols-and-practical-implementation/
78. https://www.krapton.com/fix-api-performance-issues
79. https://deepwiki.com/knightcrawler-stremio/knightcrawler/5.1-knightcrawler-addon
80. https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/api/requests/defineResourceHandler.md
81. https://peps.python.org/pep-0810/
82. https://blog.cubed.run/lazy-imports-in-django-measuring-startup-time-with-python-3-15-fd5aa742cecd
83. https://docs.python.org/3/whatsnew/3.15.html
84. https://werkzeug.palletsprojects.com/en/stable/utils/
85. https://specification.website/spec/performance/conditional-requests/
86. https://johnkavanagh.co.uk/articles/http-cache-validation-etag-last-modified/
87. https://devopsbeast.com/blog/tcp-time-wait-conntrack-exhaustion
88. https://www.netdata.cloud/guides/haproxy/haproxy-ephemeral-port-exhaustion/
89. https://rodhat.com/tips/2026-08-02-ephemeral-port-exhaustion/
90. https://render.com/docs/python-version
91. https://render.com/docs/language-support
92. https://stackoverflow.com/questions/60667265 (mesmo domínio, resultado distinto de DNS)

### Páginas aprofundadas (5)
96. https://urllib3.readthedocs.io/en/stable/user-guide.html (3 blocos completos)
97. https://flask.palletsprojects.com/en/stable/deploying/
98. https://github.com/Stremio/stremio-addon-sdk/blob/master/README.md
99. https://flask.palletsprojects.com/en/stable/deploying/gunicorn/
100. https://gunicorn.org/reference/settings/
