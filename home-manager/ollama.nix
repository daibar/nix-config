# Ollama, which runs open AI models on this computer's own GPU. Not imported by home.nix: a machine
# that wants it imports this file next to home.nix. Written for WSL with an NVIDIA card (CUDA 13 driver):
# the GPU library comes from Windows through /usr/lib/wsl/lib.
#
# It is the makers' own release: nixpkgs' CUDA build isn't in the public binary cache and would compile
# for hours. Only the CUDA 13 libraries are kept, to save disk. To update: change the version, then the
# hash ("digest" of ollama-linux-amd64.tar.zst at
# https://api.github.com/repos/ollama/ollama/releases/tags/v<version>).
#
# The server listens only on 127.0.0.1, so nothing else (not even Tailscale) can reach it. Models are in
# ~/.ollama/models. Get one with `ollama pull NAME`.
{ unstable, ... }: let
  version = "0.40.26";
  ollama = unstable.stdenvNoCC.mkDerivation {
    pname = "ollama";
    inherit version;
    src = unstable.fetchurl {
      url = "https://github.com/ollama/ollama/releases/download/v${version}/ollama-linux-amd64.tar.zst";
      sha256 = "af4d3fd9162092b20626fcf1c28903d45fffe4b32a58a10343121467122a802d";
    };
    nativeBuildInputs = [ unstable.zstd ];
    unpackPhase = "tar --zstd -xf $src";
    dontBuild = true;
    dontFixup = true; # a prebuilt program for ordinary Linux: patching it can break it
    installPhase = ''
      mkdir -p $out
      cp -r bin lib $out/
      # Keep only the CUDA 13 libraries: the others (older CUDA, Vulkan, ROCm) are gigabytes this card doesn't use.
      for dir in $out/lib/ollama/*/; do
        case "$(basename "$dir")" in cuda_v13) ;; *) rm -rf "$dir" ;; esac
      done
    '';
    meta.platforms = [ "x86_64-linux" ];
  };
in {
  home.packages = [ ollama ];
  systemd.user.services.ollama = {
    Unit.Description = "Ollama (local AI models, this computer only)";
    Service = {
      ExecStart = "${ollama}/bin/ollama serve";
      Environment = [
        "OLLAMA_HOST=127.0.0.1:11434"
        "LD_LIBRARY_PATH=/usr/lib/wsl/lib"
      ];
      Restart = "on-failure";
    };
    Install.WantedBy = [ "default.target" ];
  };
}
