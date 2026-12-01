import fs from 'node:fs'
import path from 'node:path'
import js from '@eslint/js'
import { __unstable__loadDesignSystem } from '@tailwindcss/node'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

let canonicalize = null
try {
  const stylesDir = path.resolve(import.meta.dirname, 'src/styles')
  const globalsCss = path.join(stylesDir, 'globals.css')
  if (fs.existsSync(globalsCss)) {
    const ds = await __unstable__loadDesignSystem(fs.readFileSync(globalsCss, 'utf8'), { base: stylesDir })
    if (typeof ds?.canonicalizeCandidates === 'function') {
      canonicalize = (tokens) => ds.canonicalizeCandidates(tokens, { rem: 16 })
    }
  }
} catch {
  canonicalize = null
}

/** Bắt các class Tailwind có thể viết ngắn/chuẩn hơn theo `suggestCanonicalClasses` của Tailwind v4. */
const localPlugin = {
  rules: {
    'prefer-tailwind-canonical': {
      meta: {
        type: 'suggestion',
        fixable: 'code',
        docs: { description: 'Enforce canonical Tailwind CSS v4 class names (matches Tailwind IntelliSense).' },
        schema: [],
      },
      create(context) {
        if (!canonicalize) return {}
        const cache = new Map()
        function resolveCanonical(uniqueTokens) {
          const missing = uniqueTokens.filter((t) => !cache.has(t))
          if (missing.length > 0) {
            const out = canonicalize(missing)
            for (let i = 0; i < missing.length; i++) {
              cache.set(missing[i], out[i] ?? missing[i])
            }
          }
        }
        function checkText(node, rawText, quoteOffset) {
          if (!rawText.includes('[') || !rawText.includes(']')) return
          const hits = []
          const unique = new Set()
          for (const m of rawText.matchAll(/\S+/g)) {
            const tok = m[0]
            if (!tok.includes('[') || !tok.includes(']')) continue
            if (tok.startsWith('[') && !tok.includes(':')) continue
            if (/["'\\{}]/.test(tok)) continue
            hits.push({ tok, start: m.index })
            unique.add(tok)
          }
          if (hits.length === 0) return
          resolveCanonical([...unique])
          for (const { tok, start } of hits) {
            const canonical = cache.get(tok)
            if (!canonical || canonical === tok) continue
            const absStart = node.range[0] + quoteOffset + start
            const absEnd = absStart + tok.length
            context.report({
              node,
              message: `The class \`${tok}\` can be written as \`${canonical}\`.`,
              fix: (fixer) => fixer.replaceTextRange([absStart, absEnd], canonical),
            })
          }
        }
        return {
          Literal(node) {
            if (typeof node.value === 'string' && node.raw && (node.raw.startsWith("'") || node.raw.startsWith('"'))) {
              checkText(node, node.raw.slice(1, -1), 1)
            }
          },
          TemplateElement(node) {
            if (typeof node.value?.raw === 'string') {
              checkText(node, node.value.raw, 1)
            }
          },
        }
      },
    },
  },
}

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      globals: globals.browser,
    },
  },
  {
    files: ['src/**/*.{ts,tsx}'],
    ignores: ['src/components/**/*.{ts,tsx}', 'src/**/*.test.{ts,tsx}'],
    plugins: { local: localPlugin },
    rules: {
      'local/prefer-tailwind-canonical': 'error',
    },
  },
  {
    // Component Untitled UI được CLI copy vào (giữ nguyên bản gốc để dễ cập nhật) → nới vài luật.
    files: ['src/components/**/*.{ts,tsx}'],
    rules: {
      'react-refresh/only-export-components': 'off',
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_', destructuredArrayIgnorePattern: '^_' },
      ],
    },
  },
])
