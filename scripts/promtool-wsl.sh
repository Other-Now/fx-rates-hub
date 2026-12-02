set -e
mkdir -p ~/promtool && cd ~/promtool
[ -x promtool ] || { curl -sfL https://github.com/prometheus/prometheus/releases/download/v3.5.0/prometheus-3.5.0.linux-amd64.tar.gz | tar xz --strip-components=1 prometheus-3.5.0.linux-amd64/promtool; }
cd /mnt/d/self_projects/fx-rates-hub/deploy/prometheus
~/promtool/promtool check rules rules.yml
~/promtool/promtool test rules rules_test.yml
