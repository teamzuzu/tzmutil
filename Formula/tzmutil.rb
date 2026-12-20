class Tzmutil < Formula
  desc "Manage and monitor macOS Time Machine backups"
  homepage "https://github.com/teamzuzu/tzmutil"
  url "file://#{File.expand_path("../tzmutil.py", __dir__)}"
  version "0.1.2"
  sha256 "d02876e3a62f4ca2c8f09afbca18fd5ba142982285e4d5f6491a457e3edad52c"

  depends_on :macos
  depends_on "python@3.15"

  def install
    inreplace "tzmutil.py", "#!/usr/bin/env python3", "#!#{Formula["python@3.15"].opt_bin}/python3.15"
    bin.install "tzmutil.py" => "tzmutil"
  end

  test do
    assert_match "backup-now", shell_output("#{bin}/tzmutil --help")
    assert_match "remove-all", shell_output("#{bin}/tzmutil exclusions --help")
  end
end
