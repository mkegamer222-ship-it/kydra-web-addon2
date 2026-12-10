import { proxyToOrigin } from "./proxy.mjs";

export default {
  fetch(request, env) {
    return proxyToOrigin(request, env);
  },
};
