# Open WebUI: a chat page for the local Ollama models (see ollama.nix, which this needs). Not imported by
# home.nix: a machine that wants it imports this file next to ollama.nix.
#
# It runs in a bubblewrap sandbox (open-webui/sandbox.py) with no network of its own: the only links are to
# Ollama on this PC and from this PC's 127.0.0.1:8080 to the page. Nothing else listens. To reach it from
# your own devices, serve that port with Tailscale on the machine (tailnet only), never a public funnel.
#
# Its own login: the first account made is the admin; sign-up is off for everyone else. Web search, code
# running, image making, outside AI providers, telemetry and update checks are all off. Its chats and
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
    ENABLE_WEB_SEARCH = "False";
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
