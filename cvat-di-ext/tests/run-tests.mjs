// Runs the 2D/3D issue-logger unit tests without a browser or a test framework in cvat-ui:
// transpiles real source files using TypeScript from CVAT_DIR (default: ../cvat-base),
// stubs heavy CVAT modules, and runs node:test.
//
// Usage:
//   node tests/run-tests.mjs [--cvat-dir=../cvat-base]
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const testsDir = path.dirname(fileURLToPath(import.meta.url));
const extRoot = path.resolve(testsDir, '..');
const cvatArg = process.argv.find((a) => a.startsWith('--cvat-dir='));
const defaultCvatDir = fs.existsSync(path.join(extRoot, '..', 'cvat-base')) ?
    path.join(extRoot, '..', 'cvat-base') :
    path.join(extRoot, '..', '..', 'cvat-base');
const cvatDir = path.resolve(
    cvatArg ? cvatArg.slice('--cvat-dir='.length) : (process.env.CVAT_DIR || defaultCvatDir),
);
const buildDir = path.join(testsDir, '.build');
const ts = createRequire(path.join(cvatDir, 'package.json'))('typescript');

const sources = {
    'utils/issue-params': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-params.ts'),
    './utils/issue-params': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-params.ts'),
    './issue-params': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-params.ts'),
    'utils/issue-track': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-track.ts'),
    './utils/issue-track': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-track.ts'),
    './issue-track': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-track.ts'),
    'utils/defect-menu': path.join(extRoot, 'ui/plugin/src/ts/utils/defect-menu.ts'),
    './utils/defect-menu': path.join(extRoot, 'ui/plugin/src/ts/utils/defect-menu.ts'),
    './defect-menu': path.join(extRoot, 'ui/plugin/src/ts/utils/defect-menu.ts'),
    '../utils/defect-menu': path.join(extRoot, 'ui/plugin/src/ts/utils/defect-menu.ts'),
    'utils/issue-resolution': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-resolution.ts'),
    './utils/issue-resolution': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-resolution.ts'),
    './issue-resolution': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-resolution.ts'),
    'utils/issue-taxonomy': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-taxonomy.ts'),
    './utils/issue-taxonomy': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-taxonomy.ts'),
    './issue-taxonomy': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-taxonomy.ts'),
    'utils/quick-issue-logger-core': path.join(extRoot, 'ui/plugin/src/ts/utils/quick-issue-logger-core.ts'),
    './utils/quick-issue-logger-core': path.join(extRoot, 'ui/plugin/src/ts/utils/quick-issue-logger-core.ts'),
    './quick-issue-logger-core': path.join(extRoot, 'ui/plugin/src/ts/utils/quick-issue-logger-core.ts'),
    'utils/plugin-di': path.join(extRoot, 'ui/plugin/src/ts/utils/plugin-di.ts'),
    './utils/plugin-di': path.join(extRoot, 'ui/plugin/src/ts/utils/plugin-di.ts'),
    './plugin-di': path.join(extRoot, 'ui/plugin/src/ts/utils/plugin-di.ts'),
    'utils/canvas3d-issue-bridge': path.join(extRoot, 'ui/plugin/src/ts/utils/canvas3d-issue-bridge.ts'),
    './utils/canvas3d-issue-bridge': path.join(extRoot, 'ui/plugin/src/ts/utils/canvas3d-issue-bridge.ts'),
    './canvas3d-issue-bridge': path.join(extRoot, 'ui/plugin/src/ts/utils/canvas3d-issue-bridge.ts'),
    'utils/redux': path.join(cvatDir, 'cvat-ui/src/utils/redux.ts'),
    'actions/review-actions': path.join(cvatDir, 'cvat-ui/src/actions/review-actions.ts'),
    'actions/review-qc-actions': path.join(extRoot, 'ui/plugin/src/ts/review-qc-actions.ts'),
};
const stubs = {
    'cvat-core-wrapper': path.join(testsDir, 'stubs/cvat-core-wrapper.cjs'),
    reducers: path.join(testsDir, 'stubs/reducers.cjs'),
    '../reducers': path.join(testsDir, 'stubs/reducers.cjs'),
};

const normalizeBuildRel = (specifier) => specifier.replace(/^(?:\.\.\/|\.\/)+/, '');

fs.rmSync(buildDir, { recursive: true, force: true });
for (const [name, sourceAbs] of Object.entries(sources)) {
    const { outputText } = ts.transpileModule(fs.readFileSync(sourceAbs, 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
        fileName: sourceAbs,
    });
    const output = path.join(buildDir, `${normalizeBuildRel(name)}.cjs`);
    const resolved = outputText.replace(/require\("([^"]+)"\)/g, (match, specifier) => {
        if (specifier in sources) {
            return `require(${JSON.stringify(path.join(buildDir, `${normalizeBuildRel(specifier)}.cjs`))})`;
        }
        if (specifier in stubs) {
            return `require(${JSON.stringify(stubs[specifier])})`;
        }
        return match;
    });
    fs.mkdirSync(path.dirname(output), { recursive: true });
    fs.writeFileSync(output, resolved);
}

const registeredTestSuites = [
    'canvas3d-di-bridge.test.cjs',
    'issue-params.test.cjs',
    'issue-resolution.test.cjs',
    'issue-taxonomy.test.cjs',
    'issue-track.test.cjs',
    'quick-issue-logger.test.cjs',
    'start-issue.test.cjs',
];
const discoveredTestSuites = fs.readdirSync(testsDir).filter((file) => file.endsWith('.test.cjs')).sort();
const testFiles = Array.from(new Set([...registeredTestSuites, ...discoveredTestSuites]));
const nodeModules = [path.join(cvatDir, 'node_modules'), path.join(cvatDir, 'cvat-ui/node_modules')]
    .filter((p) => fs.existsSync(p))
    .join(path.delimiter);
const result = spawnSync(
    process.execPath,
    ['--test', ...testFiles.map((file) => path.join(testsDir, file))],
    {
        stdio: 'inherit',
        env: {
            ...process.env,
            NODE_PATH: process.env.NODE_PATH ? `${nodeModules}${path.delimiter}${process.env.NODE_PATH}` : nodeModules,
        },
    },
);
process.exit(result.status ?? 1);
