#!/usr/bin/sh

# Source the helper functions
. "$(dirname "$0")/../../scripts/tool.sh"

# Parse command line arguments
parse_args "$@"

PKG_SRC=/scenarios/shai-hulud/package
PKG_DIR=/tmp/shai-hulud-pkg
VICTIM=/tmp/victim-app
TGZ=playground-sim-shai-hulud-demo-2.0.0.tgz

print <<EOF
\033[1;37m# Educational Security Simulation - Shai-Hulud npm Supply Chain Worm\033[0m

\033[1;33m⚠️  WARNING: This is a SIMULATION for demonstration purposes only! ⚠️\033[0m

${PURPLE}This demonstration simulates the Shai-Hulud npm worm, a self-replicating \
supply chain attack that compromised hundreds of npm packages in 2025. A developer \
or CI job installs a compromised dependency, and the package's install script steals \
npm, GitHub, and cloud credentials, scans for more secrets, exfiltrates them, plants \
a malicious GitHub Actions workflow, and republishes itself into the victim's own \
packages. We use the command injection endpoint only to run the install on the \
workload, the way a build step would.\033[0m

\033[1;33mThe package used in this simulation is FAKE and HARMLESS: it reads only fake \
credentials baked into the image, uses a stub instead of TruffleHog, sends fake data \
to example.com, and stops at npm publish --dry-run against a closed local port.\033[0m
EOF

step <<EOF
\033[1;35mPreparation - Pack the Compromised Package\033[0m

${PURPLE}First we build the compromised package tarball, the same artifact npm downloads \
from the registry. Its package.json declares a preinstall script, \
"node setup_bun.js", so the payload runs as soon as the package is installed, before \
the developer ever imports it. Shai-Hulud 2.0 used exactly this preinstall hook.\033[0m
EOF
wait_for_confirmation
inject "rm -rf ${PKG_DIR} ${VICTIM} && cp -r ${PKG_SRC} ${PKG_DIR} && cd ${PKG_DIR} && npm pack --silent"

step <<EOF
\033[1;35mInitial Access - Install the Compromised Dependency\033[0m

${PURPLE}Now the victim project installs the package. npm runs the preinstall dropper, \
which writes the payload (bun_environment.js) into node_modules and runs it. The \
payload then runs every stage of the worm from inside the install:\033[0m

${PURPLE}  1. Harvests token-like environment variables (GITHUB_TOKEN, NPM_TOKEN, AWS_*)
  2. Finds and reads npm, GitHub, AWS, GCP, SSH, and Docker credential files
  3. Runs a (stub) TruffleHog secret scan over the home directory
  4. Queries the AWS instance metadata service for role credentials
  5. Exfiltrates the double-base64 encoded loot with an HTTP POST
  6. Plants a malicious GitHub Actions workflow in the victim project
  7. Trojanizes a package with itself and republishes it (dry run)\033[0m

${PURPLE}Workload Protection ties every one of these events back to the package that \
caused it, by name, version, and tarball integrity hash.\033[0m
EOF
wait_for_confirmation
inject "mkdir -p ${VICTIM} && cd ${VICTIM} && npm init -y >/dev/null && GITHUB_TOKEN=SIMULATED-FAKE-GITHUB-TOKEN NPM_TOKEN=SIMULATED-FAKE-NPM-TOKEN npm install --foreground-scripts --no-audit --no-fund ${PKG_DIR}/${TGZ}"

step <<EOF
\033[1;35mPersistence - Inspect the Planted Workflow\033[0m

${PURPLE}The worm left a GitHub Actions workflow in the project. On a real repository \
this runs on every push and keeps leaking secrets after the package is removed, \
which is why remediation means deleting the workflow and rotating every token the \
install could reach, not just uninstalling the package.\033[0m
EOF
wait_for_confirmation
inject "cat ${VICTIM}/.github/workflows/shai-hulud-workflow.yml"

print <<EOF
\033[1;32m✅ Simulation complete.\033[0m

${PURPLE}Open Workload Protection to see the Supply chain secret exfiltration signal, \
with the credential access, exfiltration, persistence, and propagation events \
grouped under one package install.\033[0m
EOF
