import { readFileSync } from 'node:fs'

const registry = 'https://nexus.svc.internal.egon.top/repository/npm-public/'
const { packages } = JSON.parse(readFileSync(new URL('../package-lock.json', import.meta.url), 'utf8'))
const dependencies = Object.entries(packages).filter(([name]) => name !== '')

if (!dependencies.length) throw new Error('The npm lock is empty')

for (const [name, dependency] of dependencies) {
  if (typeof dependency.resolved !== 'string' || !dependency.resolved.startsWith(registry)
      || !/^sha512-[a-zA-Z0-9+/]+=*$/.test(dependency.integrity ?? '')) {
    throw new Error(`The npm lock requires a Nexus tarball and SHA-512 digest for ${name}`)
  }
}

console.log(`Verified ${dependencies.length} locked Nexus tarballs with SHA-512 digests`)
