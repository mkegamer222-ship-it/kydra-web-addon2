# Kydra — addon para Stremio e Nuvio

Base modular para filmes, séries e canais ao vivo. O backend Python/Flask pode ser implantado como Web Service no Render; o repositório também inclui integração com Cloudflare Pages e Workers. A home e os arquivos estáticos podem ser publicados no Pages, enquanto Pages Functions ou um Worker encaminham as rotas da API para um backend Python HTTPS. A página inicial mostra nome, disponibilidade do serviço, quantidade de fontes configuradas, nomes de exibição das fontes de filmes e séries e links para instalar e visualizar o manifest.

## Executar localmente

Requer Python 3.12+.

```sh
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m flask --app wsgi run --host 0.0.0.0 --port 5000
```

Abra `http://localhost:5000`. Para instalar no Stremio, use o botão ou copie o endereço de `/manifest.json`. O Stremio normalmente exige HTTPS para addons remotos.

### Instalar no Nuvio

O Nuvio também aceita addons pelo protocolo Stremio; não é necessário instalar um plugin separado. Use o mesmo manifest HTTPS do Kydra:

1. Em uma página do Kydra acessada por HTTPS, use **Adicionar ao Nuvio** para abrir o app em versões que suportam links `nuvio://`. O botão requer o aplicativo no mesmo dispositivo.
2. Se o aplicativo não abrir ou não suportar o link, copie o manifest na página e, no Nuvio, abra **Configurações → Addons → Adicionar addon**, cole o link HTTPS e confirme a instalação. Os nomes das opções podem variar conforme a versão do app.
3. Use a busca normal do Stremio/Nuvio e abra um filme ou episódio vindo de outro catálogo; o Kydra continua resolvendo streams pelo IMDb sem criar prateleiras próprias.

O manifest não anuncia catálogos: isso evita consultas de busca a cada tecla e remove as prateleiras personalizadas de filmes, séries e canais ao vivo. A busca e as prateleiras vêm dos outros addons instalados; o Kydra atua na resolução de streams quando um item compatível é aberto. As prateleiras próprias de canais ao vivo também deixam de aparecer. Se o addon já estiver instalado, atualize-o ou reinstale-o após o deploy.

Em HTTP, o botão do Nuvio leva ao guia manual, pois links `nuvio://` usam HTTPS. Instale separadamente em cada aplicativo. Para uso em outro dispositivo, o endereço do manifest precisa ser acessível por ele: `localhost` aponta para o próprio dispositivo, não para o servidor. Em produção, use a URL HTTPS pública do deploy. A compatibilidade efetiva e a reprodução devem ser verificadas no dispositivo e na versão do Nuvio utilizados.

## Cloudflare Pages e Workers

### Como esta integração funciona

O backend continua sendo Python/Flask. Ele usa `cryptography`, `urllib3` com sockets, `ThreadPoolExecutor` e cache SQLite; portanto, não deve ser tratado como um script que possa ser executado diretamente pelo runtime JavaScript de Pages Functions ou de um Worker. Esta integração não faz uma falsa portabilidade do backend: ela deixa a interface e os assets estáticos no **Cloudflare Pages** e encaminha as rotas Stremio para um backend Python HTTPS já implantado (por exemplo, o serviço Render existente).

Há dois modos, que podem ser usados separadamente:

- **Pages**: publica a home e `/static/*` como assets estáticos; `functions/_middleware.js` encaminha `/health`, `/manifest.json`, `/catalog/*`, `/meta/*`, `/stream/*` e `/hls/*` ao backend.
- **Worker**: `cloudflare/worker.js` é um gateway transparente que encaminha todas as rotas ao backend. Use este modo se quiser colocar um hostname/rota de Worker diretamente na frente do serviço.

Para executar o backend *sem* um serviço Python externo, seria necessário reescrever as integrações para as APIs do runtime Workers e substituir as dependências e o estado local; isso não faz parte desta camada de implantação.

### Publicar no Cloudflare Pages

1. Implante primeiro o backend Python em um host acessível por HTTPS e anote a URL de origem, por exemplo `https://seu-servico.onrender.com`.
2. Crie o projeto Pages `kydra-web-pages` (ou altere o nome em `wrangler.pages.jsonc`). Na raiz do repositório, use o comando de build `python scripts/build_cloudflare_pages.py` e o diretório de saída `cloudflare/pages/public`. O script renderiza a home a partir do template Flask e copia os assets, sem instalar as dependências Python do addon.
3. Configure `KYDRA_ORIGIN` como variável de ambiente do **Pages Functions** tanto em Preview quanto em Production, com a URL HTTPS do backend e sem caminho adicional. Para desenvolvimento local, crie um `.dev.vars` na raiz (o arquivo já é ignorado pelo Git):

   ```dotenv
   KYDRA_ORIGIN=https://seu-servico.onrender.com
   ```

4. No backend, configure `PUBLIC_BASE_URL` com a URL pública do Pages ou do domínio customizado, sem barra final, por exemplo `https://kydra-web-pages.pages.dev`. Isso faz o manifest e os streams de canais ao vivo devolverem links no hostname público do Cloudflare; `RENDER_EXTERNAL_URL` continua como fallback para instalações Render existentes.
5. Para testar e publicar com Wrangler:

   ```sh
   python scripts/build_cloudflare_pages.py
   npx wrangler@latest --config wrangler.pages.jsonc pages dev cloudflare/pages/public
   npx wrangler@latest pages project create kydra-web-pages  # apenas na primeira vez
   sh scripts/deploy_cloudflare_pages.sh
   ```

   O script de deploy sempre gera `cloudflare/pages/public` antes de executar `wrangler pages deploy`, evitando que o Wrangler procure uma pasta de assets inexistente. O diretório `functions/` na raiz é detectado pelo Pages e contém o proxy da API. Se usar o Pages conectado ao Git pelo dashboard, use o preset **None**, raiz `/`, build command `python scripts/build_cloudflare_pages.py` e output directory `cloudflare/pages/public`; deixe o Pages fazer o deploy e não configure `wrangler deploy` como deploy command. Defina `KYDRA_ORIGIN` nas variáveis/secrets de Functions para Preview e Production.

   **Importante:** `wrangler deploy` sem `pages` é o comando de Workers e não publica um projeto Pages. Sem um arquivo Wrangler padrão, ele pode perguntar se `functions/` indica Pages e escolher `no` em builds não interativos; em seguida procura assets estáticos que não existem porque `cloudflare/pages/public` é gerado e ignorado pelo Git. O arquivo padrão `wrangler.jsonc` agora aponta para o gateway Worker para que builds de Worker não façam essa detecção ambígua. Para Pages use sempre `wrangler pages deploy` (o script acima) e as configurações Pages do dashboard.

### Publicar o gateway como Worker

O Worker independente não publica a home estática; ele encaminha todas as rotas ao backend configurado. Configure `KYDRA_ORIGIN` em **Workers & Pages → Worker → Settings → Variables and Secrets** (ou no `.dev.vars` local) e associe o Worker ao hostname/rota desejado. O `wrangler.jsonc` na raiz é a configuração padrão para Workers Builds e aponta para `cloudflare/worker.js`; assim, o deploy não depende de assets estáticos nem pergunta se `functions/` é uma implantação Pages.

```sh
npx wrangler@latest dev
npx wrangler@latest deploy
```

A configuração equivalente explícita continua disponível em `wrangler.worker.jsonc` (`npx wrangler@latest --config wrangler.worker.jsonc deploy`).

A origem é validada como HTTPS (HTTP só é aceito para `localhost` durante desenvolvimento), e os cabeçalhos de encaminhamento enviados pelo cliente são substituídos pelo gateway. As respostas da API não são armazenadas no cache do subrequest do Worker. O hostname público do Worker também deve ser configurado como `PUBLIC_BASE_URL` no backend para gerar links absolutos coerentes.

### Verificações

```sh
python -m unittest discover -s tests -v
node --test tests/cloudflare_proxy.test.mjs
```

## Render

1. Conecte o repositório ao Render e crie um **Blueprint**, usando o `render.yaml`.
2. Depois do deploy, acesse a URL HTTPS do serviço e adicione o manifest ao Stremio.
3. Opcionalmente, defina `TMDB_API_KEY` (chave v3) para buscar títulos em português e no idioma original, melhorando a identificação na fonte ZapZap. Sem a chave, usa-se o título do Cinemeta.
4. `PORT` é fornecida pelo Render; `/health` verifica apenas se o servidor responde. O plano gratuito pode adormecer e demorar a responder.
5. O Blueprint usa Gunicorn com **um worker e oito threads**, dimensionado para reduzir memória duplicada no Render Free sem transformar chamadas externas lentas em processos extras, `--keep-alive 65` para manter a conexão do roteador e `--worker-tmp-dir /dev/shm` para o heartbeat do worker não depender de disco. Se o serviço já existia e não atualizar o comando automaticamente, em **Settings → Start Command** use `gunicorn --bind 0.0.0.0:$PORT --worker-class gthread --workers 1 --threads 8 --timeout 60 --keep-alive 65 --worker-tmp-dir /dev/shm wsgi:app` e faça um novo deploy. A variável `KYDRA_WARMUP=1` (ativada no `render.yaml`) aquece a sessão da fonte ZapZap, a playlist de canais e a conexão do Cinemeta no boot, para o primeiro usuário não pagar essas latências; remova a variável para desativar. A variável `KYDRA_DISK_CACHE=1` (também no `render.yaml`) liga o cache em disco de busca e metadados — sobrevive a reinícios da instância e é apagado no deploy, como o resto do disco efêmero do Free. O modo Free pode suspender o serviço após inatividade; a latência do primeiro acesso após a suspensão é da plataforma e não pode ser removida com otimizações no app. A página usa imagens otimizadas e os arquivos estáticos ficam em cache por uma hora.

## Desempenho

O backend foi otimizado com base em uma pesquisa aprofundada de 100 páginas (`docs/pesquisa-otimizacao-backend.md`):

- **Pooling de conexões HTTP** (`app/services/http.py`, sobre `urllib3`): todas as chamadas externas — Cinemeta, TMDB, ZapZap, Carnaval, Ligeirinho, playlist e relay HLS — reaproveitam conexões TCP/TLS por host, eliminando DNS + handshake (1–4 RTTs, dezenas a centenas de ms) por chamada. Os erros de transporte são convertidos em `URLError` para manter a semântica do `urlopen` anterior; o relay valida cada salto de redirecionamento.
- **Compressão gzip** (nível 5, limiar 1 KB) das respostas JSON/HTML quando o cliente envia `Accept-Encoding: gzip` — corta em ~90% o tamanho de payloads grandes de metadados.
- **Falha-rápida (circuito)** no Cinemeta e no TMDB: após uma falha de rede, as chamadas seguintes retornam em menos de 1 ms durante 8 s em vez de prender a thread no timeout.
- **Cache de servidor das playlists relayed** (2 s, com coalescência; corpos acima de 256 KB não são retidos) — o header `no-store` entregue ao cliente não muda.
- **Home renderizada uma vez por origem** e `sort_keys` desligado no JSON.
- **Executores dimensionados** (fontes 5/8, metadados 4) e `heavy_gate` de 5 para não descartar trabalho sob rajadas, com 8 threads WSGI reservando espaço para health, estáticos e relay.
- **Warm-up de boot** (`KYDRA_WARMUP=1`) e **Python 3.14** no Render.
- **Cache em disco de busca e metadados** (`KYDRA_DISK_CACHE=1`, ativo no `render.yaml`): Cinemeta/TMDB, metadados por ID das fontes e buscas de catálogo são persistidos em SQLite (`app/services/diskcache.py`, `/tmp/kydra_cache.sqlite3`) por 6–24 h atrás dos caches em memória — um reinício do processo (deploy, crash, suspensão) não refaz as chamadas externas do zero. Só grava acertos (falhas nunca são persistidas), só valores JSON estáveis (nunca URLs de stream, que expiram em minutos) e qualquer falha de disco degrada silenciosamente para o cache em memória. Desligado por padrão fora do Render.
- Benchmark reproduzível: `PYTHONPATH=. python scripts/benchmark.py`.

## Organização

- `app/routes.py`: contrato HTTP do Stremio e página inicial.
- `app/providers/registry.py`: registro das fontes.
- `app/providers/zapptv/`: pasta exclusiva da primeira fonte, exibida como **ZapZap**.
  - `adapter.py`: adaptação ao contrato interno.
  - `reference/`: cliente e schema de referência da fonte (imports ajustados para o pacote).
- `app/providers/carnaval/`: fonte, exibida como **Carnaval**, com identificação por título e reprodução direta.
- `app/providers/ligeirinho/`: fonte somente de streams, exibida como **🏃 Ligeirinho 🏃**. Usa os IDs IMDb da busca do Cinemeta e consulta `addon.fastcine.cc/c/<chave>/stream/...` diretamente, sem busca ou metadados próprios. A chave pode ser trocada pela variável `LIGEIRINHO_KEY` (`c:xxxxxxxx`, `v:xxxxxxxx` ou apenas `xxxxxxxx`).
- `app/providers/bike/`: fonte somente de streams, exibida como **🚲 Bike 🚲**. Consome o addon BXStreams (`https://bxteam.cloud`) por ID IMDb direto, sem busca nem metadados próprios; os cartões promocionais da origem são descartados. A origem limita 10 buscas por minuto por IP (429 e depois 403 por 600 s): o cliente espaça as consultas em 6 segundos, respeita o `Retry-After`, entra em cooldown ao ser bloqueado e guarda cada resposta por 2 minutos para reabrir o mesmo título sem gastar cota.
- `app/providers/live/`: catálogo de canais ao vivo, normalização da playlist e streams HLS.
- `app/services/`: metadados externos e formatação dos streams.
- `app/templates/`: página inicial.
- `tests/`: testes isolados, sem acesso a fontes externas; os testes de cada fonte ficam em `tests/providers/<fonte>/`.

Para incluir outra fonte, crie uma pasta exclusiva `app/providers/<fonte>/` com seu adaptador e seus arquivos de suporte, e uma pasta correspondente em `tests/providers/<fonte>/`. No adaptador, implemente `prefix`, `search(kind, query)`, `meta(kind, resid)` e `streams(kind, resid, season, episode)` e registre-a em `registry.py`. Para oferecer streams a partir de IDs IMDb, implemente `streams_for_id(kind, identifier)` para fontes com suporte direto a IMDb ou `streams_for_imdb(kind, metadata, season, episode)` para fontes que dependem de metadados do Cinemeta. Fontes somente de streams podem omitir busca e metadados e definir `prefix = None`. Os identificadores devem ter prefixo único e ID numérico; fontes de TV ao vivo podem usar slugs estáveis. A primeira integração oferece metadados, episódios e links de reprodução disponíveis para acesso não VIP; suas rotas de busca não são anunciadas no manifest. Séries são agrupadas conforme a fonte as entrega (uma entrada por temporada). Os streams usam links diretos, redirecionadores ou relay do terceiro, com URLs de curta duração e cabeçalhos via `proxyHeaders` quando necessários. Não são cacheados pelo Kydra. A fonte externa pode limitar ou bloquear títulos, e a reprodução depende do cliente e da disponibilidade dos servidores terceiros; não foi testada em um player neste ambiente. A fonte Carnaval também resolve metadados, detalhes e episódios por identificadores; sua busca própria não é anunciada no manifest. Para IDs IMDb de outros catálogos, procura filmes e séries pelos títulos do Cinemeta e alternativas do TMDB, e retorna apenas correspondências únicas, episódios identificados e opções não marcadas como VIP ou prévia. Como não depende de ID IMDb direto, a identificação é heurística; títulos ambíguos são descartados. Os streams são diretos e incluem cabeçalhos via `behaviorHints.proxyHeaders`; isso exige um player compatível e pode falhar no Stremio Web ou em versões do Nuvio que não apliquem esses cabeçalhos. Sua busca foi consultada externamente, mas a reprodução real não foi verificada neste ambiente. Na primeira, títulos de outros catálogos usam metadados do Cinemeta e busca por títulos alternativos do TMDB quando configurado; variantes próximas só são aceitas com confirmação por ano ou imagem. Filmes e a primeira temporada são conferidos pelo ano quando disponível. Com a chave TMDB, a identificação também pode funcionar quando o Cinemeta estiver indisponível. Esse casamento é heurístico e pode falhar, por exemplo quando o título está em outro idioma. O comportamento real depende da disponibilidade da fonte e precisa ser validado em ambiente com acesso a ela; falhas de busca/reprodução retornam listas vazias.

## Canais ao vivo

A fonte de canais ao vivo lê uma playlist M3U, remove marcadores de qualidade dos nomes, deduplica entradas e gera IDs `kydratv:<slug>`. O manifest não publica catálogo `tv`, portanto não cria prateleira nem inicia buscas de canais; as rotas de metadados e reprodução continuam disponíveis para IDs conhecidos em `/meta/tv/` e `/stream/tv/`.

A playlist fica em cache por cinco minutos por worker. Se uma atualização temporária falhar, o último catálogo válido continua disponível. Cada canal oferece apenas a opção **Compatibilidade**, usando um relay HLS interno do Kydra Web. O relay aplica o `User-Agent` exigido pela origem e reescreve variantes, segmentos, chaves e demais URIs das playlists para que o player não dependa diretamente das restrições da origem.

O relay aceita hosts de mídia configurados em `LIVE_RELAY_ALLOWED_HOSTS` (padrão: `zuply.top`) e IPs públicos alcançados por redirecionamento, somente nas portas 80/443. IPs privados, loopback e portas incomuns são bloqueados. Para incluir um CDN legítimo, informe os hosts separados por vírgula. As rotas `/hls/` também têm limite de requisições e bloqueio de `HEAD`. Não há cartões de doação nem rótulos de terceiros nas respostas.

## Privacidade e segurança

Os arquivos da integração estão no repositório a pedido. **A página usa nomes fictícios para as fontes**, mas isso não torna a integração secreta: quem tiver acesso ao repositório pode ler o código, e clientes do Stremio podem ver os URLs de mídia/imagens retornados. A rota de streams é pública e pode ser acionada por terceiros. Use um repositório privado se necessário, nunca inclua credenciais pessoais ou arquivos de sessão no Git, e consulte os termos e direitos de uso das fontes. Na primeira fonte, os resultados não incluem streams marcados VIP ou previews; nenhuma tentativa é feita para contornar acesso pago. As opções de filmes e séries e a página mostram ⚡ ZapZap ⚡, 🎭 Carnaval 🎭, 🏃 Ligeirinho 🏃 e 🚲 Bike 🚲; canais ao vivo não recebem nome fictício. A fonte Carnaval devolve URLs de mídia diretamente ao cliente, com os cabeçalhos necessários, sem proxy de mídia no servidor. O Ligeirinho devolve os links `https://addon.fastcine.cc/p/<token>.mp4` da fonte como vieram, sem proxy; os tokens expiram e são gerados de novo a cada consulta, por isso não são cacheados. A Bike devolve URLs MP4 diretas dos painéis da origem, também sem proxy; os links rotam entre consultas e são mantidos no cache curto de 2 minutos da fonte. Nos canais ao vivo, a única opção exposta usa o relay do próprio Kydra Web, que busca a mídia no backend.

## Testes

```sh
python -m unittest discover -s tests -v
```


## Desempenho e sobrecarga

O manifest anuncia somente `meta` e `stream`, com `catalogs: []`: o addon não cria prateleiras próprias nem recebe buscas enquanto o usuário digita. Rotas de catálogo antigas respondem imediatamente com lista vazia por padrão (`ENABLE_CATALOGS=False`), inclusive para clientes que ainda conservem um manifest antigo. Os streams continuam resolvendo itens abertos a partir de outros catálogos; a lista final é reordenada por conteúdo — dublado antes de neutro antes de legendado e, dentro de cada grupo, maior qualidade primeiro — sem privilegiar nenhuma fonte (empates mantêm a ordem de chegada: ZapZap, Carnaval, Ligeirinho e Bike). Toda lista de streams não vazia — filmes, séries e canais ao vivo — traz a entrada **💛 Apoie o projeto** em segundo lugar, logo após o primeiro stream, apontando para o Discord do projeto (`https://discord.gg/yZqpxb8X3J`); respostas vazias continuam vazias. Metadados IMDb combinados usam cache de 30 segundos; metadados de fonte por ID são cacheados por 10 minutos e anunciados com validade de 5 minutos ao cliente. Fontes, metadados e tarefas idênticas em andamento continuam limitados por executores por processo. Cinemeta e TMDB são consultados em paralelo; a requisição aguarda metadados por até 10 segundos e fontes por até 25 segundos. Tarefas de rede já iniciadas podem continuar depois da resposta, e timeouts de socket não garantem a duração total. O Kydra não guarda links de reprodução. No Render Free, no máximo três requisições de metadados/streams são admitidas simultaneamente, preservando capacidade para health, estáticos e relay; as demais recebem HTTP 503 e `Retry-After: 2`. Caches e limites são em memória, por processo; com `KYDRA_DISK_CACHE=1` a busca e os metadados também ficam em disco e sobrevivem ao reinício (URLs de stream nunca são cacheadas). Isso reduz carga de busca e memória duplicada, mas não elimina a latência de fontes externas.

## Proteção HTTP

As rotas de streams, metadados e relay HLS têm limites locais por IP e por processo, e a página recebe cabeçalhos de segurança. `HEAD` nesses recursos é bloqueado para não executar chamadas às fontes. Respostas de streams usam `Cache-Control: no-store`; playlists do relay também usam `no-store`, enquanto segmentos podem ser cacheados por quatro horas. O CORS dos recursos Stremio permanece aberto para compatibilidade. O código e as chaves da integração devem ficar em repositório privado e variáveis de ambiente, respectivamente.

O limite em memória é **por processo**, não compartilhado entre processos ou instâncias; reinícios apagam os contadores. O Blueprint usa um worker, então os limites locais valem para esse processo. Se você escalar horizontalmente, cada instância terá seus próprios caches e contadores. Não substitui um WAF/rate limit distribuído (por exemplo na borda ou com armazenamento compartilhado), nem impede engenharia reversa: manifest, recursos e URLs retornadas aos clientes podem ser inspecionados. Para controlar acesso de verdade seria necessária autenticação própria por usuário, compatível com a instalação no Stremio.

`TRUST_PROXY_HOPS=1` está configurado no Blueprint Render para usar o endereço encaminhado pelo proxy mais próximo. Em outros ambientes, deixe ausente (padrão `0`) a menos que exista um proxy confiável configurado; valores incorretos permitem falsificar IP ou agrupar usuários. Ajuste os limites em `app/__init__.py` se necessário. O health check permanece público e sem limitação.
