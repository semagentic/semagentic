"use strict";

const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Exercise the editor in each test's VM without rendering a page or opening a connection.
const filename = path.join(__dirname, "../../semagentic/web/app.js");
const source = fs.readFileSync(filename, "utf8");
const startup = /\brender\s*\(\s*\)\s*;?\s*enterApp\s*\(\s*\)\s*;?\s*$/;
if (!startup.test(source)) throw new Error("Cannot identify editor startup in " + filename);
module.exports = new vm.Script(source.replace(startup, ""), { filename });
