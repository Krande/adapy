import ts from "typescript";

/**
 * Specifiers of the modules that `source` imports at run time: import statements, re-exports and import().
 *
 * What names types only does not count, `import {type A}` neither: the build removes the whole statement,
 * as tsconfig.json does not set `verbatimModuleSyntax`. An import of a value that is only used as a type
 * does count, although the build removes that too.
 */
export function runtimeImports(source: string, fileName = "module.ts"): string[] {
    const out: string[] = [];
    const visit = (node: ts.Node): void => {
        if (ts.isImportDeclaration(node)) {
            if (!importsTypesOnly(node.importClause)) out.push(textOf(node.moduleSpecifier));
        } else if (ts.isExportDeclaration(node)) {
            if (node.moduleSpecifier && !node.isTypeOnly && !namesTypesOnly(node.exportClause)) out.push(textOf(node.moduleSpecifier));
        } else if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword) {
            const specifier = node.arguments[0];
            if (specifier && ts.isStringLiteralLike(specifier)) out.push(specifier.text);
        }
        ts.forEachChild(node, visit);
    };
    visit(ts.createSourceFile(fileName, source, ts.ScriptTarget.ESNext));
    return out;
}

const textOf = (specifier: ts.Expression): string => (specifier as ts.StringLiteral).text;

/** Whether a clause is `import type ...`, or has no default import and names types only. */
function importsTypesOnly(clause: ts.ImportClause | undefined): boolean {
    if (!clause) return false; // import "./sideEffect"
    return clause.isTypeOnly || (!clause.name && namesTypesOnly(clause.namedBindings));
}

/** Whether `bindings` is `{type A, type B}`. */
function namesTypesOnly(bindings: ts.NamedImportBindings | ts.NamedExportBindings | undefined): boolean {
    if (!bindings || !(ts.isNamedImports(bindings) || ts.isNamedExports(bindings))) return false;
    const names: readonly (ts.ImportSpecifier | ts.ExportSpecifier)[] = bindings.elements;
    return names.length > 0 && names.every((name) => name.isTypeOnly);
}
