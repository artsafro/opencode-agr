const fs = require("node:fs");
const validator = require("../../modules/gltf/node_modules/gltf-validator");
validator.validateBytes(new Uint8Array(fs.readFileSync(process.argv[2])), {
  format: "glb",
  maxIssues: 100,
  externalResourceFunction: async () => { throw new Error("External resources require a separate package review"); }
}).then(report => process.stdout.write(JSON.stringify(report.issues)))
  .catch(error => { console.error(error); process.exitCode = 1; });
