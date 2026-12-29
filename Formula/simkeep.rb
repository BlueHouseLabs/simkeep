class Simkeep < Formula
  desc "Keeps a Mac's iOS simulator runtimes and simulators the way a rules file says"
  homepage "https://github.com/bluehouselabs/simkeep"
  url "https://github.com/bluehouselabs/simkeep/archive/refs/tags/v0.3.0.tar.gz"
  sha256 "3b3434288f55ba647dfc091743e2b1e1c285db75790c20f54bb7d0159fa9ceaf"
  license "MIT"
  head "https://github.com/bluehouselabs/simkeep.git", branch: "main"

  depends_on :macos
  depends_on "python@3.15"

  def install
    libexec.install "simkeep"
    python = formula_opt_bin("python@3.15")/"python3.15"
    (bin/"simkeep").write <<~SH
      #!/bin/bash
      export PYTHONPATH="#{libexec}"
      exec "#{python}" -m simkeep "$@"
    SH
  end

  def caveats
    <<~EOS
      Write your rules file, then see what it would change:
        simkeep init
        simkeep plan
      To apply the rules every morning (and get a notification when a change waits for your OK):
        brew services start simkeep
    EOS
  end

  service do
    run [opt_bin/"simkeep", "apply", "--quiet", "--notify"]
    run_type :cron
    cron "0 9 * * *"
    environment_variables PATH: std_service_path_env
    log_path var/"log/simkeep.log"
    error_log_path var/"log/simkeep.log"
  end

  test do
    assert_match "simkeep", shell_output("#{bin}/simkeep --version")
  end
end
