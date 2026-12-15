# Pesquisa e medições de economia de banda (15/12/2026)

## Conclusões aplicadas

- Brotli e gzip são negociados por `Accept-Encoding`, respeitando pesos e valores
  zero; `Vary: Accept-Encoding` separa as representações nos caches. Conteúdo
  já comprimido e respostas parciais não são recomprimidos. [MDN: compressão](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Compression),
  [MDN: Accept-Encoding](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Accept-Encoding).
- Respostas reutilizáveis são comprimidas uma vez por entrada no cache. Brotli
  usa nível 5 para limitar o custo na criação de catálogos; nível 11 em tempo
  de requisição pode custar muito mais CPU. [Comparação de níveis](https://dev.to/tabishhassan5121472/brotli-vs-gzip-tested-16-smaller-files-but-level-11-took-53x-longer-1poa).
- ETags e 304 evitam retransmitir respostas inalteradas. O validador fraco de
  texto estático é compartilhável entre variantes, enquanto respostas preparadas
  usam ETags específicas dos bytes de cada representação. [RFC 9110: validators](https://www.rfc-editor.org/rfc/rfc9110.html#section-8.8).
- Streams podem conter URLs com token e permanecem `no-store`: uma economia por
  cache não justificaria devolver links vencidos. O SDK Stremio prevê controles
  de cache, mas não garante o tempo de vida dos links do provedor. [Stremio SDK](https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/api/requests/defineStreamHandler.md).
- O mínimo de urllib3 foi elevado para 2.6 e Brotli para 1.2 devido à correção
  de descompressão excessiva em leituras limitadas. Isso não impõe limite a
  chamadas de leitura sem limite nem elimina todos os riscos de dados externos.
  [Advisory urllib3](https://github.com/urllib3/urllib3/security/advisories/GHSA-2xpw-w6gg-jr37).

## Medição local de corpos

Medidos com Flask test client, `create_app([])`, sem proxy ou tráfego externo;
valores em bytes, apenas corpo da resposta. Não representam o consumo total em
produção, cabeçalhos, TLS nem a proporção de clientes que negociam cada formato.

| Rota | Sem compressão | gzip | Brotli | Economia Brotli vs. sem compressão |
|---|---:|---:|---:|---:|
| `/` | 7605 | 2535 | 2367 | 68,9% |
| `/manifest.json` | 904 | 573 | 540 | 40,3% |
| `/static/css/home.css` | 13973 | 4178 | 3936 | 71,8% |
| `/static/js/home.js` | 1175 | 540 | 469 | 60,1% |

As medições variam conforme configuração, fontes e versões das bibliotecas.
O tráfego dos provedores só diminui quando eles aceitam e enviam a compressão
solicitada; a economia real requer métricas de produção.

## Pesquisa complementar — redução das respostas HTTP

- Arquivos conhecidos da página recebem URL com hash SHA-256 do conteúdo e
  `max-age=31536000, immutable` apenas quando o hash atual confere. URLs antigas,
  hashes inválidos e o logo anunciado no manifest mantêm a política anterior.
  Isso pode evitar downloads e revalidações repetidos em clientes ou caches que
  respeitem a diretiva; não elimina o primeiro download. [MDN: Cache-Control](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Cache-Control).
- O resultado de preflight CORS autorizado pode ser reutilizado por até 600 s
  pelo navegador. Requisições reais continuam verificando a origem, e o efeito
  depende do navegador e de a chamada exigir preflight. [MDN: Access-Control-Max-Age](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Access-Control-Max-Age).
- `kydra-logo.png`: 91.253 → 82.930 bytes (−9,1%); ícone: 30.164 → 25.745
  bytes (−14,6%). Recompressão PNG sem perdas com Zopfli, conferindo dimensões,
  metadados e todos os pixels RGBA com Pillow. O formato continua PNG.
- Para respostas preparadas com gzip e Brotli, se o cliente indicar a mesma
  preferência para ambos, servimos a menor versão. Pesos diferentes continuam
  sendo respeitados. Respostas dinâmicas seguem com compressão moderada para
  não sobrecarregar o serviço.
- Não foi ativado cache de streams: URLs podem expirar e impedir reprodução;
  incidentes reais ilustram o risco de guardá-las por tempo indevido. [Exemplo](https://github.com/Tomartsh/Stremio-KanBoxAddon/pull/9).

Medições de arquivos não permitem inferir economia sobre os 538 MB do painel.
Ative `KYDRA_BANDWIDTH_METRICS=1` para identificar categorias e codificações
mais relevantes no uso real; a métrica local mede corpos, não cabeçalhos/TLS.
