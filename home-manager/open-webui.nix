# Open WebUI: a chat page for the local Ollama models (see ollama.nix, which this needs). Not imported by
# home.nix: a machine that wants it imports this file next to ollama.nix.
#
# It runs in a bubblewrap sandbox (open-webui/sandbox.py) with no network of its own: the only links are to
# Ollama on this PC and from this PC's 127.0.0.1:8080 to the page. Nothing else listens. To reach it from
# your own devices, serve that port with Tailscale on the machine (tailnet only), never a public funnel.
#
# Web search: the Brave Search API only, off in each chat until you switch it on there (the "Web search" toggle
# under the message box). It reads Brave's result snippets, not whole pages, so the only site it can reach is
# api.search.brave.com, through the sandbox's HTTPS proxy (open-webui/sandbox.py --web-allow). (DuckDuckGo
# was the first choice, but it answers this PC's automated searches with a bot check.) The API key is in
# Bitwarden Secrets Manager (agent-ops, open-webui.brave-search-api-key); write it to the secrets file with
# `bws secret get <id> | jq -r '"BRAVE_SEARCH_API_KEY=" + .value' > ~/.local/share/open-webui/secrets.env`
# then `chmod 600` it. Without the file the page starts as before, and searches fail with a message.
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
    WEB_SEARCH_ENGINE = "brave";
    WEB_SEARCH_RESULT_COUNT = "5";
    WEB_SEARCH_CONCURRENT_REQUESTS = "1";                 # Brave's free tier allows one request a second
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
        "--web-allow" "api.search.brave.com" "--secrets" "${state}/secrets.env"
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
