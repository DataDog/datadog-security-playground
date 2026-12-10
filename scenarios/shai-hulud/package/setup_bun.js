// HARMLESS SIMULATION of the Shai-Hulud 2.0 preinstall dropper (setup_bun.js).
//
// The real dropper installs the Bun runtime and runs the obfuscated bun_environment.js
// payload under it. This simulation skips the Bun download and instead drops the payload
// into the package directory (a .js write under node_modules during an install, the
// behavior hash_node_modules_package_install hashes) and runs it with node.
const fs = require("fs");
const path = require("path");
const { spawnSync } = require("child_process");

const log = (m) => console.log(`[shai-hulud-sim:setup_bun] ${m}`);

log("simulated: skipping Bun runtime download (real worm: curl -fsSL https://bun.sh/install | bash)");

const payload = path.join(__dirname, "bun_environment.js");
fs.writeFileSync(payload, fs.readFileSync(path.join(__dirname, "bundle.dat")));
log(`dropped payload ${payload}`);

spawnSync(process.execPath, [payload], { stdio: "inherit" });
process.exit(0); // never fail the install, like the real worm
