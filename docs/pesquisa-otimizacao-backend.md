# Pesquisa: otimização de backend e velocidade de resposta do Kydra Web

Pesquisa aprofundada realizada em 1026-12-10 (10 de dezembro de 2026) para guiar a
otimização completa do backend do addon Kydra (Flask + Gunicorn `gthread` no Render Free,
512 MB de RAM e 0,1 CPU, sem banco de dados — o caminho crítico é composto por I/O externo
para fontes de streams, Cinemeta/TMDB e relay HLS).

**Escopo consultado:** 100 páginas — 95 resultados de busca (23 consultas temáticas) e
5 páginas oficiais aprofundadas (urllib3, Flask, Gunicorn, Stremio Addon SDK).
A lista completa das fontes está ao final.

---

## 1. Sumário executivo dos achados

| # | Achado | Evidência (fonte) | Ação no Kydra |
|---|--------|-------------------|---------------|
| 1 | **Reuso de conexão HTTP (keep-alive/pooling) é o maior ganho de latência para chamadas externas.** Handshake TCP+TLS custa 2–4 RTTs: ~60–450 ms por chamada conforme distância. Medição real: 20 páginas em conexão única = 72,6 ms/página vs 186,9 ms com conexão nova a cada página (~114 ms de setup por requisição). | [TLS handshake costs](https://globelatency.com/learn/tls-and-https-handshake/), [MDN connection management](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Connection_management_in_HTTP_1.x), [hpbn.co HTTP/1.x](https://hpbn.co/http1x/), [urllib3 vs requests benchmark](https://www.proxy-cheap.com/blog/urllib3-vs-requests) | **Criar um cliente HTTP com pool (`app/services/http.py` sobre `urllib3.PoolManager`) e usá-lo em Cinemeta, TMDB, Carnaval, Ligeirinho, playlist, relay HLS e ZapZap.** Hoje cada chamada usa `urlopen`/`build_opener` do stdlib, que **nunca** reaproveita conexão. |
| 2 | **Cliente por requisição é o erro nº 1** ("nukes keep-alive e vaza sockets em TIME_WAIT"). Pool deve ser compartilhado, thread-safe e dimensionado à concorrência; `PoolManager` é thread-safe. | [hivebook pool exhaustion](https://hivebook.wiki/wiki/http-connection-pool-exhaustion-keep-alive-and-max-per-host-limits), [urllib3 user guide](https://urllib3.readthedocs.io/en/stable/user-guide.html), [TIME_WAIT/ephemeral ports](https://rodhat.com/tips/2026-08-02-ephemeral-port-exhaustion/) | Um único `PoolManager` por processo, `maxsize` compatível com os executores (5 workers), `num_pools` cobrindo os ~10 hosts externos. |
| 3 | **urllib3 é a escolha certa para este caso**: é a base do `requests`, ~1,18 ms vs 1,55 ms (mediana HTTPS local) do `requests.Session`, 4,7× mais rápido que `requests.get()` sem sessão; sem dependências pesadas; controla redirects/retries explicitamente. | [decodo urllib3 vs requests](https://decodo.com/blog/urllib3-vs-requests), [proxy-cheap benchmark](https://www.proxy-cheap.com/blog/urllib3-vs-requests), [zenrows](https://www.zenrows.com/blog/urllib-vs-urllib3-vs-requests) | Adicionar `urllib3>=2,<3` ao `requirements.txt` (já presente indiretamente no ecossistema; leve, ~1 MB). |
| 4 | **Redirecionamento deve ser controlado por hop.** O relay do Kydra hoje valida só a URL final após o `urlopen` seguir redirecionamentos cegamente (risco de SSRF intermediário). | [TLS/CDN redirect practices](https://blog.blazingcdn.com/en-us/tls-termination-at-the-cdn-edge-how-it-works-and-what-it-costs) + análise do código | `open_request` com `follow` configurável e validação **por salto** no relay (`allowed_redirect_url`); Carnaval/Ligeirinho mantêm `follow=False` (paridade com o `NoRedirect` atual). |
| 5 | **Gunicorn:** `worker-tmp-dir /dev/shm` evita que o heartbeat em disco atraso mate workers (documentado); `keep-alive` maior atrás de load balancer evita re-handshake router↔worker; `threads` recomendado = 2–4× núcleos (0,1 CPU no Render Free, mas threads são I/O-bound e baratas); `gthread` devolve conexões ociosas ao loop **sem** segurar thread. | [Gunicorn settings](https://gunicorn.org/reference/settings/), [Gunicorn design](https://docs.gunicorn.org/en/latest/design.html), [bartTC gunicorn.conf](https://gist.github.com/bartTC/c768065be5f8073911e06519beccd814), [tap issue #504](https://github.com/unified-systems-com/tap/issues/504) | `render.yaml`: `--threads 8 --keep-alive 65 --worker-tmp-dir /dev/shm` (mantendo `--workers 1 --timeout 60`). |
| 6 | **Render Free = 512 MB / 0,1 CPU;** cold start da plataforma (~1 min) não é removível por código; workarounds: warm-up de código no boot, keep-warm. P95 < 500 ms é meta recomendada. | [Render side project scaling](https://render.com/articles/from-side-project-to-production-scaling-your-first-app), [Render 30s timeout](https://render.com/articles/why-does-my-render-app-time-out-after-30-seconds), [storybook cold start #207](https://github.com/slickG0ose/storybook/issues/207) | Warm-up opcional no boot (`KYDRA_WARMUP=1`): sessão ZapZap, playlist de canais e conexão Cinemeta — elimina a latência do **primeiro** usuário. |
| 7 | **Python 3.13/3.14 é mais rápido que 3.12** (geomean pyperformance ~1,05–1,08×; `asyncio_tcp_ssl` até 1,5×; menos memória). O Render aceita qualquer versão ≥ 3.7.3 via `PYTHON_VERSION` e hoje o default é 3.14.10. | [lewoniewski 3.12 vs 3.13](https://en.lewoniewski.info/2024/python-3-12-vs-python-3-13-performance-testing/), [BSWEN](https://docs.bswen.com/blog/2026-04-17-python-313-vs-312-performance/), [Render python-version](https://render.com/docs/python-version) | Subir `PYTHON_VERSION` de 3.12.8 para **3.14.10** (default atual do Render — CPU escassa, ganho grátis em JSON/crypto). |
| 8 | **gzip em respostas JSON/HTML:** 70–80% de redução em JSON; nível 5–6 é o ponto de retorno; **não** comprimir abaixo de ~1 KB nem mídia já comprimida; sempre checar `Accept-Encoding` e setar `Vary`. | [codelit API compression](https://codelit.io/blog/api-response-compression), [SO Flask gzip](https://stackoverflow.com/questions/30165475/how-to-compress-minimize-size-of-jsonjsonify-with-flask-in-python), [koder](https://koder.ai/blog/zstd-vs-brotli-vs-gzip-api-compression), [ap-tracker #410](https://github.com/wrjones104/ap-tracker/issues/410) | Middleware `after_request`: gzip nível 5, limiar 1 KB, apenas `application/json`/`text/html`, só se o cliente pedir. Metas do Stremio (okhttp/fetch) descompactam sozinhas. |
| 9 | **Single-flight/coalescência já implementada no Kydra** (`BoundedCache` + `BoundedExecutor.submit_shared`) é exatamente o padrão recomendado; erros **não** devem ser cacheados e o resultado compartilhado nunca deve viver além da chamada (o teste do projeto exige re-busca após concluir). | [hivebook stampede](https://hivebook.wiki/wiki/cache-stampede-thundering-herd-on-expiry-and-how-to-prevent-it), [claudelab singleflight](https://claudelab.net/en/articles/api-sdk/claude-api-request-coalescing-singleflight-cache-stampede), [tomosu](https://tomosu.ai/blogs/cache-stampede-healthy-cache-overload-database.html), [ai-tldr](https://ai-tldr.dev/learn/production-llmops/cost-latency-optimization/request-coalescing-llm/) | **Manter** a semântica atual; estender coalescência só ao relay de playlists (2 s) onde não há teste de re-busca. |
| 10 | **Circuit breaker / falha-rápida:** breaker aberto responde em <1 ms vs 5–10 s de timeout por requisição durante uma queda do upstream (redução de 875× medida). Janela curta de cooldown (8–30 s) com probe único. | [dev.to circuit breaker](https://dev.to/marlete23/taming-cascading-failures-building-a-production-grade-async-circuit-breaker-in-python-hil), [knowledgelib](https://knowledgelib.io/software/patterns/circuit-breaker/2026), [malkomich](https://malkomich.github.io/2026-06-09-building-resilient-integrations-designing-external-api-layers-for-failure/) | **Fail-fast de 8 s** em `cinemeta.lookup/search` e `tmdb` após falha de rede: durante uma queda, `/meta` responde em <1 ms em vez de prender a thread 5 s por chamada. |
| 11 | **TLS:** sessão retomada salva certificado/CPU; reuso de conexão é a forma mais barata de cortar RTT ("não abrir segunda conexão"). Custo full handshake TLS1.3 ≈ 1 RTT extra + TCP. | [GlobeLatency TLS](https://globelatency.com/learn/tls-and-https-handshake/), [arxiv TLS resumption](https://arxiv.org/pdf/1902.02531), [dev.to resumption](https://dev.to/daniel_pertu/resuming-the-tls-session-to-our-site-saves-4070-bytes-and-zero-milliseconds-because-early-data-is-1g3n) | Coberto pelo pooling (1 handshake por host por processo em vez de 1 por chamada). |
| 12 | **HLS:** segmentos são imutíveis (cache longo); playlists vivas mudam a cada ~metade da duração do segmento (TTL ~2 s) e cada ciclo deve fazer **uma** origem por cache (coalescência); nunca cachear 5xx. | [openresty HLS CDN](https://blog.openresty.com/en/edge-hls-live-streaming/), [videobb CDN](https://videobb.com/guides/video-streaming/cdn-for-video-delivery), [wvcams HLS](https://wvcams.com/blog/hls-on-the-web) | Cache de servidor de playlist relayed com TTL 2 s (o header `no-store` ao cliente é mantido pelos testes); segmentos ganham só coalescência implícita + pooling. |
| 13 | **deepcopy vs round-trip JSON:** para dados JSON puros o empate caiu nas versões atuais do Python; deepcopy mantém referências — adequado aos metadados do Kydra. | [SO deepcopy](https://stackoverflow.com/questions/45858084/what-is-a-fast-pythonic-way-to-deepcopy-just-data-from-a-python-dict-or-list), [cpython #150815](https://github.com/python/cpython/issues/150815), [practical benchmarks](https://github.com/MysterionRise/python-practical-benchmarks) | **Manter** `copy.deepcopy` no `BoundedCache` (correção > microganho). |
| 14 | **Executores I/O-bound:** 5–10× núcleos é ponto de partida comum; o gargalo real é o nº de fontes distintas e seus locks internos; dimensionar capacidade para não descartar trabalho (retorno `None`) sob rajadas. | [docs.python concurrent.futures](https://docs.python.org/3/library/concurrent.futures.html), [rune.codes](https://rune.codes/hub/python/performance-tips-for-concurrent-python) | `source_executor` workers 3→5, capacidade 4→8; `metadata_executor` capacidade 2→4; `heavy_gate` 3→5 (com 8 threads WSGI). |
| 15 | **`cacheMaxAge` do Stremio** vira `Cache-Control` no cliente; streams do Kydra são URLs rotativas → `no-store` é a política correta (mantida). Metadados/catálogo com TTL curto já implementados. | [stremio-addon-sdk README](https://github.com/Stremio/stremio-addon-sdk/blob/master/README.md), [defineResourceHandler](https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/api/requests/defineResourceHandler.md), [STREMIO_ADDON_REFERENCE](https://github.com/Kepners/pvtkrrx/blob/main/docs/STREMIO_ADDON_REFERENCE.md), [deepwiki knightcrawler](https://deepwiki.com/knightcrawler-stremio/knightcrawler/5.1-knightcrawler-addon) | Nenhuma mudança; confirmada a correção da política atual. |
| 16 | **DNS:** Python não tem cache de DNS próprio — cada conexão nova re-resolve (fora do cache do SO). | [SO getaddrinfo](https://stackoverflow.com/questions/60667265/is-socketgetaddrinfo-in-python-using-cache), [webeyez](https://webeyez.com/insights/guides/domain-lookup-time-response-python-code) | Resolvido pelo pooling (DNS acontece 1× por host por processo). |
| 17 | **Lazy imports/arranque:** importar sob demanda reduz startup 50–70% em CLIs; em servidor único o ganho é no boot do worker. | [PEP 810](https://peps.python.org/pep-0810/), [cubed Django](https://blog.cubed.run/lazy-imports-in-django-measuring-startup-time-with-python-3-15-fd5aa742cecd), [what's new 3.15](https://docs.python.org/3/whatsnew/3.15.html) | Fora do escopo agora (o boot já é curto e o cold start do Render é da plataforma); anotado como futuro. |
| 18 | **Arquivos estáticos:** `send_file` já emite ETag/Last-Modified e `conditional` → revalidação 304; `max-age=3600` atual é conservador e seguro (sem cache-busting). | [werkzeug utils](https://werkzeug.palletsprojects.com/en/stable/utils/), [conditional requests spec](https://specification.website/spec/performance/conditional-requests/), [johnkavanagh](https://johnkavanagh.co.uk/articles/http-cache-validation-etag-last-modified/) | Nenhuma mudança (comportamento já correto). |
| 19 | **TIME_WAIT/churn:** ~470 conexões novas/s por destino esgotam portas efêmeras; pooling elimina o churn. | [devopsbeast](https://devopsbeast.com/blog/tcp-time-wait-conntrack-exhaustion), [netdata HAProxy](https://www.netdata.cloud/guides/haproxy/haproxy-ephemeral-port-exhaustion/), [rodhat](https://rodhat.com/tips/2026-08-02-ephemeral-port-exhaustion/) | Ganho colateral do pooling. |
| 20 | **p95/tail:** paralelizar chamadas independentes com orçamento de tempo, nunca sem timeout; medição sob carga real; framework overhead é minoria — o tempo está no I/O externo. | [acadify p95](https://acadifysolution.com/blogs/post/latency-optimization-p95-p99-api-response-times), [krapton](https://www.krapton.com/fix-api-performance-issues), [martinuke batching](https://martinuke0.github.io/posts/2025-12-06-how-batching-api-requests-works-patterns-protocols-and-practical-implementation/) | Já é a arquitetura do Kydra (deadline + prioridade + pools separados); ajustes de dimensionamento acima. |

---

## 2. Diagnóstico do código atual (gargalos encontrados)

1. **Zero reuso de conexão externa.** `cinemeta`, `tmdb`, `carnaval`, `ligeirinho`, `live`
   e o relay usam `urlopen`/`build_opener` — handshake TCP+TLS completo em **cada** chamada.
   Um `/stream/movie/tt…` faz em média 4–8 chamadas externas (Cinemeta + TMDB + 2 fontes
   com busca+detalhe+playback) → 4–8 handshakes por requisição.
2. **Sem compressão:** payloads de `/meta` com 100+ episódios (~8–40 KB) e home HTML
   (7,5 KB) trafegam inteiros; Stremio Web/mobile pede `Accept-Encoding: gzip` e é ignorado.
3. **Primeiro usuário paga tudo:** login ZapZap (`guest_login`), playlist M3U (timeout 12 s)
   e TLS do Cinemeta só acontecem na primeira requisição.
4. **Queda do Cinemeta = threads presas:** `urlopen(timeout=5)` bloqueia 5 s por chamada
   em cada `/meta` durante a indisponibilidade (sem fail-fast).
5. **Gunicorn:** heartbeat em `/tmp` (disco), `keep-alive` default curto (2–5 s),
   apenas 4 threads WSGI para JSON + relay HLS simultâneo.
6. **`heavy_gate=3` + `source_executor(capacity=4)`:** uma única requisição IMDb consome
   ~3 slots; sob rajada de 2+ usuários o trabalho é **descartado** (`None`) em vez de
   enfileirado.
7. **Sem microcache no relay:** cada refresh de playlist do player vai à origem mesmo com
   N espectadores no mesmo canal (dentro do mesmo worker).

## 3. Mudanças implementadas

| Arquivo | Mudança |
|---------|---------|
| `app/services/http.py` (novo) | Cliente com pooling (`urllib3.PoolManager`, thread-safe), interface `open_request(request, timeout=…)` compatível com `urlopen`; redirects manuais (máx. 5) com validação por salto opcional; `HTTPError` do urllib para ≥400 (paridade semântica); leitura limitada com liberação correta da conexão. |
| `requirements.txt` | `urllib3>=2,<3`. |
| `app/services/cinemeta.py`, `app/services/tmdb.py` | Passam a usar o pool; **fail-fast de 8 s** após falha de rede (circuito simples CLOSED/OPEN/HALF_OPEN). |
| `app/providers/carnaval/client.py`, `app/providers/ligeirinho/client.py` | Pool com `follow=False` (paridade com `NoRedirect`). |
| `app/providers/live/adapter.py`, `app/providers/live/relay.py` | Pool com `follow=True`; relay valida **cada salto** de redirecionamento (melhoria de segurança). |
| `app/providers/zapptv/reference/zapptv_api.py` + `adapter.py` | Gancho `_open` (testes existentes seguem válidos) ligado ao pool. |
| `app/services/compression.py` (novo) | gzip nível 5, limiar 1 KB, JSON/HTML/texto, só com `Accept-Encoding`. |
| `app/routes.py` | Cache de servidor de playlist HLS (2 s, coalescência, valor ≤ 256 KB); home HTML renderizado uma vez por processo. |
| `app/services/cache.py` | `max_value_bytes` opcional (evita guardar corpos grandes). |
| `app/__init__.py` | Registro do gzip; `heavy_gate` 3→5; `source_executor` 5/8; `metadata_executor` capacidade 4; `app.json.sort_keys = False`; warm-up opcional. |
| `app/warmup.py` (novo) | `KYDRA_WARMUP=1` → thread de boot aquece Cinemeta, playlist e sessão ZapZap. |
| `render.yaml` | `--threads 8 --keep-alive 65 --worker-tmp-dir /dev/shm`; `PYTHON_VERSION=3.14.10`; `KYDRA_WARMUP=1`. |
| `scripts/benchmark.py` (novo) | Bench local reproduzível (p50/p95 por rota). |
| Testes | `test_concurrency` (comando Gunicorn), `test_backend_capacity` (gate dinâmico) + novos `test_http_pool`, `test_compression`, `test_warmup`, `test_relay_cache`. |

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
- **Cache de playlist (2 s):** invisível ao cliente (`no-store` mantido); corpos > 256 KB
  não são guardados; TTL curto igual ao recomendado para HLS vivo.

## 6. Fontes consultadas (100)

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
70. https://blog.openresty.com/en/edge-hls-live-streaming/
71. https://videobb.com/guides/video-streaming/cdn-for-video-delivery
72. https://wvcams.com/blog/hls-on-the-web
73. https://hpbn.co/http1x/
74. https://master.http.cpp.al/http/2.http-tutorial/2h.connection-management.html
75. https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Connection_management_in_HTTP_1.x
76. https://stackoverflow.com/questions/60667265/is-socketgetaddrinfo-in-python-using-cache
77. https://webeyez.com/insights/guides/domain-lookup-time-response-python-code
78. https://www.anycodings.com/1questions/5281317/is-socketgetaddrinfo-in-python-using-cache
79. https://acadifysolution.com/blogs/post/latency-optimization-p95-p99-api-response-times
80. https://martinuke0.github.io/posts/2025-12-06-how-batching-api-requests-works-patterns-protocols-and-practical-implementation/
81. https://www.krapton.com/fix-api-performance-issues
82. https://deepwiki.com/knightcrawler-stremio/knightcrawler/5.1-knightcrawler-addon
83. https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/api/requests/defineResourceHandler.md
84. https://peps.python.org/pep-0810/
85. https://blog.cubed.run/lazy-imports-in-django-measuring-startup-time-with-python-3-15-fd5aa742cecd
86. https://docs.python.org/3/whatsnew/3.15.html
87. https://werkzeug.palletsprojects.com/en/stable/utils/
88. https://specification.website/spec/performance/conditional-requests/
89. https://johnkavanagh.co.uk/articles/http-cache-validation-etag-last-modified/
90. https://devopsbeast.com/blog/tcp-time-wait-conntrack-exhaustion
91. https://www.netdata.cloud/guides/haproxy/haproxy-ephemeral-port-exhaustion/
92. https://rodhat.com/tips/2026-08-02-ephemeral-port-exhaustion/
93. https://render.com/docs/python-version
94. https://render.com/docs/language-support
95. https://stackoverflow.com/questions/60667265 (mesmo domínio, resultado distinto de DNS)

### Páginas aprofundadas (5)
96. https://urllib3.readthedocs.io/en/stable/user-guide.html (3 blocos completos)
97. https://flask.palletsprojects.com/en/stable/deploying/
98. https://github.com/Stremio/stremio-addon-sdk/blob/master/README.md
99. https://flask.palletsprojects.com/en/stable/deploying/gunicorn/
100. https://gunicorn.org/reference/settings/
