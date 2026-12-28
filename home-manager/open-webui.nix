# Open WebUI: a chat page for the local Ollama models (see ollama.nix, which this needs). Not imported by
# home.nix: a machine that wants it imports this file next to ollama.nix.
#
# It runs in a bubblewrap sandbox (open-webui/sandbox.py) with no network of its own: the only links are to
# Ollama on this PC and from this PC's 127.0.0.1:8080 to the page. Nothing else listens. To reach it from
# your own devices, serve that port with Tailscale on the machine (tailnet only), never a public funnel.
#
# Web search: Kagi's Search API only, off in each chat until you switch it on there (the "Web search" toggle
# under the message box). One message with search on is one Kagi search (query generation is off), and Kagi
# bills each search, so the proxy stops after 40 a day (--web-daily-cap; the count is in STATE/web-count.json).
# It reads Kagi's result snippets, not whole pages, so the only site it can reach is kagi.com, through the
# sandbox's HTTPS proxy (open-webui/sandbox.py --web-allow). (DuckDuckGo bot-checks this PC's searches.)
# The API key is in Bitwarden Secrets Manager (agent-ops, kagi.api-key); write it to the secrets file with
# `(umask 077; bws secret get <id> -o json | python3 -c 'import json,sys; print("KAGI_SEARCH_API_KEY=" +
# json.load(sys.stdin)["value"])' > ~/.local/share/open-webui/secrets.env)`, which leaves it at mode 600. Without the file the page starts as before, and searches fail with a message.
#
# Its own login: the first account made is the admin; sign-up is off for everyone else. Code running, image
# making, tools, outside AI providers, telemetry and update checks are all off. Its chats and
# accounts are in ~/.local/share/open-webui (mode 700).
{ unstable, config, ... }: let
  port = 8080;
  state = "${config.xdg.dataHome}/open-webui";
  settings = {
    WEBUI_NAME = "Local chat";
    WEBUI_AUTH = "True";
    ENABLE_SIGNUP = "False";
    ENABLE_PERSISTENT_CONFIG = "False"; # these settings win over anything changed in the admin page
    DEFAULT_USER_ROLE = "pending";
    ENABLE_OLLAMA_API = "True";
    ENABLE_OPENAI_API = "False";
    ENABLE_DIRECT_CONNECTIONS = "False";
    ENABLE_WEB_SEARCH = "True";
    WEB_SEARCH_ENGINE = "kagi";
    WEB_SEARCH_RESULT_COUNT = "5";
    WEB_SEARCH_CONCURRENT_REQUESTS = "1";
    ENABLE_SEARCH_QUERY_GENERATION = "False";             # search the message as typed: one paid search, not several
    SSL_CERT_FILE = "${unstable.cacert}/etc/ssl/certs/ca-bundle.crt"; # the sandbox has no /etc/ssl
    BYPASS_WEB_SEARCH_WEB_LOADER = "True";                # use result snippets; don't fetch the pages
    BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL = "True";   # no embedding model on this PC (offline mode)
    ENABLE_WEB_SEARCH_CONFIRMATION = "False";
    ENABLE_CODE_EXECUTION = "False";
    ENABLE_CODE_INTERPRETER = "False";
    ENABLE_IMAGE_GENERATION = "False";
    ENABLE_COMMUNITY_SHARING = "False";
    ENABLE_MESSAGE_RATING = "False";
    ENABLE_EVALUATION_ARENA_MODELS = "False";
    ENABLE_VERSION_UPDATE_CHECK = "False";
    OFFLINE_MODE = "True";
    HF_HUB_OFFLINE = "1";
    RAG_EMBEDDING_MODEL_AUTO_UPDATE = "False";
    RAG_RERANKING_MODEL_AUTO_UPDATE = "False";
    ANONYMIZED_TELEMETRY = "False";
    DO_NOT_TRACK = "True";
    SCARF_NO_ANALYTICS = "True";
    TZ = "America/New_York";
  };
  names = builtins.attrNames settings;
in {
  systemd.user.services.open-webui = {
    Unit = {
      Description = "Open WebUI (chat page for local models, sandboxed)";
      After = [ "ollama.service" ];
      Wants = [ "ollama.service" ];
    };
    Service = {
      ExecStart = builtins.concatStringsSep " " [
        "${unstable.python3}/bin/python3" "-I" "${./open-webui/sandbox.py}"
        "--python" "${unstable.python3}/bin/python3" "--state" state "--port" (toString port)
        "--web-allow" "kagi.com" "--web-daily-cap" "40" "--secrets" "${state}/secrets.env"
        "--" "${unstable.open-webui}/bin/open-webui" "serve" "--host" "127.0.0.1" "--port" (toString port)
      ];
      # Quoted, because systemd splits an unquoted value at spaces.
      Environment = map (n: "\"${n}=${settings.${n}}\"") names ++ [ "\"SANDBOX_KEEP=${builtins.concatStringsSep " " names}\"" ];
      Restart = "on-failure";
      RestartSec = 10;
    };
    Install.WantedBy = [ "default.target" ];
  };
}
