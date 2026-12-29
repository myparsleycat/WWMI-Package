// Creates a draft GitHub release of the next fork revision. semantic-release's commit analyzer decides whether the
// conventional commits since the last fork release call for one and its notes generator writes the notes. The
// version is not semantic-release's: it is the official WWMI version in WuWa-Model-Importer.ini and a revision, as
// in 1.2.2.1, which semantic-release cannot calculate.
//
// The workflow runs it in two steps around the build provenance attestation:
//   plan     builds both archives in build/draft-release and writes the step outputs.
//   publish  checks the attestation for both archives, the declaration and the version before uploading the draft.
// --dry-run prints the version and notes and builds both archives locally without calling GitHub.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { appendFileSync, copyFileSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { fileURLToPath } from "node:url";
import { analyzeCommits } from "@semantic-release/commit-analyzer";
import { generateNotes } from "@semantic-release/release-notes-generator";

const root = fileURLToPath(new URL("../../", import.meta.url));
const outputDir = join(root, "build", "draft-release");
const mainIni = "WWMI/Core/WWMI/WuWa-Model-Importer.ini";
const pluginConfig = { preset: "conventionalcommits" };
const releaseTag = /^v(\d+)\.(\d+)\.(\d+)\.(\d+)$/;
const releasesPath = `repos/${process.env.GITHUB_REPOSITORY}/releases`;
// Attesting the version binds the package to its release, so an older attested package cannot be republished
// under a newer tag.
const versionSubject = "wwmi-package-release-version";

function archiveNames(version, releases) {
  const { requires } = JSON.parse(readFileSync(join(root, "compatibility.json"), "utf8"));
  const protectedName = requires.length > 0 || releases.some(({ assets }) =>
    assets.some(({ name }) => name.endsWith("-nhd.zip")));
  const depsVersion = git("show", "HEAD:Dependency/VERSION");
  if (!/^(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}$/.test(depsVersion)) {
    throw new Error("Dependency/VERSION must contain a version in X.Y.Z format.");
  }
  return {
    archive: `WWMI-PACKAGE-v${version}${protectedName ? "-nhd" : ""}.zip`,
    dependencies: `WWMI-DEPS-v${depsVersion}.zip`,
  };
}

async function checkDraft(releases, version, sha, archives) {
  const tag = `v${version}`;
  const draft = releases.find(({ tag_name }) => tag_name === tag);
  if (draft && (!draft.draft || draft.target_commitish !== sha)) {
    throw new Error(`${tag} is published or targets another commit: ${draft.html_url}`);
  }
  const repo = `repos/${process.env.GITHUB_REPOSITORY}`;
  const refs = await github(`${repo}/git/matching-refs/tags/${tag}`);
  if (refs.some(({ ref }) => ref === `refs/tags/${tag}`)) {
    if (!draft || (await github(`${repo}/commits/refs/tags/${tag}`)).sha !== sha) {
      throw new Error(`Tag ${tag} does not belong to this draft.`);
    }
  }
  if (draft?.assets.some(({ name }) => name.endsWith(".zip") && !Object.values(archives).includes(name))) {
    throw new Error(`Conflicting package in draft ${tag}.`);
  }
  return draft;
}

const bundleName = (version) => `WWMI-PACKAGE-v${version}.sigstore.json`;

function git(...args) {
  return execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim();
}

function report(message) {
  console.log(message);
  if (process.env.GITHUB_STEP_SUMMARY) {
    appendFileSync(process.env.GITHUB_STEP_SUMMARY, `${message}\n`);
  }
}

function setOutputs(outputs) {
  const lines = Object.entries(outputs).map(([name, value]) => `${name}=${value}\n`);
  appendFileSync(process.env.GITHUB_OUTPUT, lines.join(""));
}

async function github(path, method = "GET", body, headers = {}) {
  const response = await fetch(new URL(path, `${process.env.GITHUB_API_URL}/`), {
    method,
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${process.env.GITHUB_TOKEN}`,
      "Content-Type": "application/json",
      ...headers,
    },
    body,
  });
  if (!response.ok) {
    throw new Error(`GitHub ${method} ${path} failed (${response.status}): ${await response.text()}`);
  }
  if (response.status !== 204) {
    return response.json();
  }
}

async function listReleases() {
  const releases = [];
  for (let page = 1; ; page++) {
    const batch = await github(`${releasesPath}?per_page=100&page=${page}`);
    releases.push(...batch);
    if (batch.length < 100) {
      return releases;
    }
  }
}

function compareTags(a, b) {
  const [, ...partsA] = releaseTag.exec(a);
  const [, ...partsB] = releaseTag.exec(b);
  for (let i = 0; i < partsA.length; i++) {
    const order = Number(partsA[i]) - Number(partsB[i]);
    if (order !== 0) {
      return order;
    }
  }
  return 0;
}

// The repository keeps the official version, as the desktop app reads it: "global $wwmi_version = 1.22" is 1.2.2.
function officialVersion() {
  const match = /^global \$wwmi_version = (\d+)\.(\d)(\d*)[ \t]*\r?$/m.exec(git("show", `HEAD:${mainIni}`));
  if (!match) {
    throw new Error(`${mainIni} has no global $wwmi_version line.`);
  }
  return `${match[1]}.${match[2]}.${match[3] || "0"}`;
}

// The commits of the next release follow the last fork release, or the commit that set the official version the
// fork is based on when there is none.
function lastRelease() {
  const tags = git("tag", "--merged", "HEAD", "--list", "v*").split("\n").filter((tag) => releaseTag.test(tag));
  const gitTag = tags.sort(compareTags).at(-1);
  if (gitTag) {
    return { gitTag, gitHead: git("rev-list", "-n", "1", gitTag) };
  }
  return { gitHead: git("log", "-n", "1", "--format=%H", "-G", "^global \\$wwmi_version", "--", mainIni) };
}

function commitsSince(gitHead) {
  return git("log", "--format=%H%x1f%cI%x1f%B%x1e", `${gitHead}..HEAD`)
    .split("\x1e")
    .map((record) => record.trim())
    .filter(Boolean)
    .map((record) => {
      const [hash, committerDate, message] = record.split("\x1f");
      return { hash, commit: { long: hash, short: hash.slice(0, 7) }, committerDate, message };
    });
}

// A revision counts once its tag exists or a draft release names it, so two drafts never share one.
function nextVersion(base, takenTags) {
  const revisions = takenTags
    .filter((tag) => releaseTag.test(tag) && tag.startsWith(`v${base}.`))
    .map((tag) => Number(releaseTag.exec(tag)[4]));
  return `${base}.${Math.max(0, ...revisions) + 1}`;
}

async function calculateRelease(head, takenTags) {
  const last = lastRelease();
  const commits = commitsSince(last.gitHead);
  const context = { cwd: root, env: process.env, logger: console, commits, options: {} };
  // The fork's changes before its first release are not conventional commits, so that release does not wait for one.
  if (last.gitTag && !(await analyzeCommits(pluginConfig, context))) {
    report(`No release-worthy commits since ${last.gitTag ?? last.gitHead}.`);
    return;
  }

  const base = officialVersion();
  const version = nextVersion(base, takenTags);
  const gitTag = `v${version}`;
  const server = process.env.GITHUB_SERVER_URL ?? "https://github.com";
  const repository = process.env.GITHUB_REPOSITORY ?? "myparsleycat/WWMI-Package";
  const notes = await generateNotes(pluginConfig, {
    ...context,
    lastRelease: last,
    nextRelease: { version, gitTag, gitHead: head },
    options: { repositoryUrl: `${server}/${repository}` },
  });
  return { gitTag, version, notes };
}

function packageRelease(directory, version, notes, archives) {
  mkdirSync(directory, { recursive: true });
  const notesFile = join(directory, "notes.md");
  // package_release.py writes its own "## WWMI <version>" heading.
  writeFileSync(notesFile, notes.replace(/^## [^\n]*\n+/, ""));
  const script = join(root, "scripts", "package_release.py");
  execFileSync(
    process.platform === "win32" ? "python" : "python3",
    ["-I", script, "--version", version, "--notes-file", notesFile, "--output-dir", directory],
    { stdio: "inherit" },
  );
  execFileSync(process.platform === "win32" ? "python" : "python3", [
    "-I", join(root, "scripts", "release_compatibility.py"),
    process.env.GITHUB_REPOSITORY ?? "myparsleycat/WWMI-Package", version, join(directory, "compatibility.json"),
  ], { stdio: "inherit" });
  const { archive } = archives;
  if (archive.endsWith("-nhd.zip")) {
    renameSync(join(directory, `WWMI-PACKAGE-v${version}.zip`), join(directory, archive));
  }
  writeFileSync(join(directory, versionSubject), version);
}

function sha256(data) {
  return createHash("sha256").update(data).digest("hex");
}

function requireAttested(bundle, version, assets) {
  const statement = JSON.parse(Buffer.from(bundle.dsseEnvelope.payload, "base64").toString("utf8"));
  for (const { name, digest } of [...assets, { name: versionSubject, digest: `sha256:${sha256(version)}` }]) {
    const hash = statement.subject.find((subject) => subject.name === name)?.digest?.sha256;
    if (!hash || digest !== `sha256:${hash}`) {
      throw new Error(`${bundleName(version)} does not attest ${name}.`);
    }
  }
}

async function completeDraft(release, version, archives) {
  const uploaded = (name) => release?.assets.find((asset) =>
    asset.name === name && asset.state === "uploaded" && asset.size > 0);
  const assets = [...Object.values(archives), "compatibility.json"].map(uploaded);
  const bundle = uploaded(bundleName(version));
  if (!bundle || assets.some((asset) => !asset)) return false;
  const data = await github(`${releasesPath}/assets/${bundle.id}`, "GET", undefined, { Accept: "application/octet-stream" });
  requireAttested(data, version, assets);
  return true;
}

async function dryRunRelease() {
  const head = git("rev-parse", "HEAD");
  const candidate = await calculateRelease(head, git("tag", "--list", "v*").split("\n"));
  if (!candidate) {
    return;
  }
  const directory = mkdtempSync(join(tmpdir(), "wwmi-release-"));
  try {
    packageRelease(directory, candidate.version, candidate.notes, archiveNames(candidate.version, []));
    const body = readFileSync(join(directory, `release-v${candidate.version}.md`), "utf8");
    report(`Next release ${candidate.gitTag} at ${head}:\n\n${body}`);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

function requireWorkflowCommit() {
  const sha = process.env.GITHUB_SHA;
  if (git("rev-parse", "HEAD") !== sha) {
    throw new Error(`The checkout is not the workflow commit ${sha}.`);
  }
  return sha;
}

async function plan() {
  const sha = requireWorkflowCommit();
  const releases = await listReleases();
  const drafts = releases.filter(({ draft, tag_name }) => draft && releaseTag.test(tag_name));
  const release = drafts.find(({ target_commitish }) => target_commitish === sha);
  const candidate = release
    ? { gitTag: release.tag_name, version: release.tag_name.slice(1) }
    : await calculateRelease(sha, [...git("tag", "--list", "v*").split("\n"), ...drafts.map(({ tag_name }) => tag_name)]);
  if (!candidate) {
    setOutputs({ version: "" });
    return;
  }

  const { gitTag, version } = candidate;
  const archives = archiveNames(version, releases);
  await checkDraft(releases, version, sha, archives);
  const conflictingDraft = drafts.find((draft) => draft !== release);
  if (conflictingDraft) {
    throw new Error(`Publish or delete the existing draft before running this workflow again: ${conflictingDraft.html_url}`);
  }
  if (await completeDraft(release, version, archives)) {
    report(`Draft release ${gitTag} already has all assets: ${release.html_url}`);
    setOutputs({ version: "" });
    return;
  }

  // A draft left by a failed run keeps its notes; its package is built and attested again.
  rmSync(outputDir, { recursive: true, force: true });
  packageRelease(outputDir, version, candidate.notes ?? "", archives);
  setOutputs({
    version,
    archive: join(outputDir, archives.archive),
    dependencies: join(outputDir, archives.dependencies),
    compatibility: join(outputDir, "compatibility.json"),
    "version-file": join(outputDir, versionSubject),
  });
}

async function publish() {
  const sha = requireWorkflowCommit();
  const version = process.env.RELEASE_VERSION;
  if (!version || !process.env.ATTESTATION_BUNDLE) {
    throw new Error("RELEASE_VERSION and ATTESTATION_BUNDLE must be set.");
  }
  const gitTag = `v${version}`;
  const releases = await listReleases();
  const archives = archiveNames(version, releases);
  let release = await checkDraft(releases, version, sha, archives);
  const archive = join(outputDir, archives.archive);
  const dependencies = join(outputDir, archives.dependencies);
  const notice = archive.endsWith("-nhd.zip") ? `Use a compatibility-aware Nahida Desktop build to install ${basename(archive)}.\n\n` : "";
  const compatibility = join(outputDir, "compatibility.json");
  const bundle = join(outputDir, bundleName(version));
  copyFileSync(process.env.ATTESTATION_BUNDLE, bundle);
  const asset = (path) => ({ name: basename(path), digest: `sha256:${sha256(readFileSync(path))}` });
  const deps = asset(dependencies);
  requireAttested(JSON.parse(readFileSync(bundle, "utf8")), version, [asset(archive), deps, asset(compatibility)]);

  const conflict = releases.find((release) => !release.draft && release.assets.some(
    ({ name, digest }) => name === deps.name && digest !== deps.digest));
  if (conflict) {
    throw new Error(`Update Dependency/VERSION. The digest of ${deps.name} does not match ${conflict.tag_name}.`);
  }

  try {
    release ??= await github(releasesPath, "POST", JSON.stringify({
      tag_name: gitTag,
      target_commitish: sha,
      name: `WWMI ${gitTag}`,
      body: notice + readFileSync(join(outputDir, `release-v${version}.md`), "utf8"),
      draft: true,
    }));

    // Remove the old bundle first so a partial upload cannot pass the retry check.
    const uploadUrl = release.upload_url.split("{")[0];
    const assets = [
      [archive, "application/zip"],
      [dependencies, "application/zip"],
      [compatibility, "application/json"],
      [bundle, "application/json"],
    ];
    for (const [path] of assets.toReversed()) {
      const existing = release.assets?.find((asset) => asset.name === basename(path));
      if (existing) {
        await github(`${releasesPath}/assets/${existing.id}`, "DELETE");
      }
    }
    for (const [path, contentType] of assets) {
      const name = basename(path);
      const url = new URL(uploadUrl);
      url.searchParams.set("name", name);
      const data = readFileSync(path);
      const uploaded = await github(url, "POST", data, { "Content-Type": contentType });
      if (uploaded.name !== name || uploaded.state !== "uploaded" || uploaded.digest !== `sha256:${sha256(data)}`) {
        throw new Error(`Upload verification failed for ${name}.`);
      }
    }
    report(`Draft release ${gitTag} with ${archives.archive}, ${archives.dependencies}, compatibility and provenance: ${release.html_url}`);
  } catch (error) {
    if (release) {
      console.error(`Draft release: ${release.html_url}`);
    }
    throw error;
  }
}

const commands = { plan, publish, "--dry-run": dryRunRelease };
const command = commands[process.argv[2]];
try {
  if (!command) {
    throw new Error(`Usage: draft-release.mjs ${Object.keys(commands).join(" | ")}`);
  }
  await command();
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
