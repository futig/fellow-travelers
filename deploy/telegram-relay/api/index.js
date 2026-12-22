import { relay } from "../lib/relay.js";

export default {
  fetch(request) {
    return relay(request, process.env);
  },
};
