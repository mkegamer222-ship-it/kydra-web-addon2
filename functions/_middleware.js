import { isBackendPath, proxyToOrigin } from "../cloudflare/proxy.mjs";

export async function onRequest(context) {
  const pathname = new URL(context.request.url).pathname;
  if (!isBackendPath(pathname)) {
    return context.next();
  }
  return proxyToOrigin(context.request, context.env);
}
