# Open WebUI: a chat page for the local Ollama models (see ollama.nix, which this needs). Not imported by
# home.nix: a machine that wants it imports this file next to ollama.nix.
#
# It runs in a bubblewrap sandbox (open-webui/sandbox.py) with no network of its own: the only links are to
# Ollama on this PC, from this PC's 127.0.0.1:8080 to the page, and HTTPS to Google's sign-in hosts.
# Nothing else listens. To reach it from your own devices, serve that port with Tailscale on the machine
# (tailnet only, with HTTPS for Google sign-in), never a public funnel.
#
# Its own login: the first account made is the admin; sign-up is off for everyone else. With Google set up
# in the settings file below, an existing account signs in with Google and the password form can be turned
# off. Web search, code running, image making, outside AI providers, telemetry and update checks are all
# off. Its chats and accounts are in ~/.local/share/open-webui (mode 700).
{ unstable, config, ... }: let
  port = 8080;
  state = "${config.xdg.dataHome}/open-webui";
  # This machine's own settings, kept out of the repo (mode 600, optional). For Google sign-in:
  #   WEBUI_URL=https://<machine>.<tailnet>.ts.net
  #   GOOGLE_REDIRECT_URI=https://<machine>.<tailnet>.ts.net/oauth/google/callback
  #   GOOGLE_CLIENT_ID=bws:<secret name>       (bws: values are read from Bitwarden Secrets Manager at start)
  #   GOOGLE_CLIENT_SECRET=bws:<secret name>
  #   ENABLE_LOGIN_FORM=False                  (once Google sign-in works: no password login)
  #   ENABLE_PASSWORD_AUTH=False
  envFile = "${config.xdg.configHome}/open-webui/settings.env";
  settings = {
    WEBUI_NAME = "Local chat";
    WEBUI_AUTH = "True";
    ENABLE_SIGNUP = "False";
    ENABLE_PERSISTENT_CONFIG = "False"; # these settings win over anything changed in the admin page
    ENABLE_OAUTH_PERSISTENT_CONFIG = "False";
    ENABLE_OAUTH_SIGNUP = "False"; # Google sign-in only for accounts that already exist here...
    OAUTH_MERGE_ACCOUNTS_BY_EMAIL = "True"; # ...matched by their email address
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
        # Google sign-in: the server checks each login with Google, so these hosts (HTTPS only) are let out.
        "--allow-host" "accounts.google.com" "--allow-host" "oauth2.googleapis.com"
        "--allow-host" "openidconnect.googleapis.com" "--allow-host" "www.googleapis.com"
        "--env-file" envFile
        "--" "${unstable.open-webui}/bin/open-webui" "serve" "--host" "127.0.0.1" "--port" (toString port)
      ];
      # Quoted, because systemd splits an unquoted value at spaces.
      Environment = map (n: "\"${n}=${settings.${n}}\"") names ++ [
        "\"SANDBOX_KEEP=${builtins.concatStringsSep " " names}\""
        # Outside the sandbox only: for bws: values in the settings file.
        "PATH=%h/.local/bin:/usr/bin:/bin"
        "BWS_TOKEN_FILE=%h/.config/agent-ops/secrets/bws-agent-ops.token"
      ];
      Restart = "on-failure";
      RestartSec = 10;
    };
    Install.WantedBy = [ "default.target" ];
  };
}
