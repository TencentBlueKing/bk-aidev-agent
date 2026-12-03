import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

import { applyComponentContract } from './component-contract-rules.mjs';

const [sourceDirectory, option, ...extra] = process.argv.slice(2);
if (!sourceDirectory || sourceDirectory.startsWith('-') || (option && option !== '--check') || extra.length) {
  throw new Error('用法：node scripts/generate-component-contract.mjs <组件库源码根目录> [--check]');
}
const root = path.resolve(sourceDirectory);
const target = fileURLToPath(new URL('../generative-ui/', import.meta.url));
const settings = ts.readConfigFile(path.join(root, 'tsconfig.json'), ts.sys.readFile);
if (settings.error) throw new Error(ts.flattenDiagnosticMessageText(settings.error.messageText, '\n'));
const options = ts.convertCompilerOptionsFromJson(settings.config.compilerOptions, root).options;
const entry = path.join(root, 'packages/bkui-vue/components.ts');
if (!fs.existsSync(entry)) throw new Error(`找不到组件库公开入口 ${entry}`);
// 解析源码本身的 @bkui-vue 别名。外部类型从 chat-x 已安装的组件依赖解析，
// 使干净的源码检出也可以用于生成，无须构建或修改组件库。
const require = createRequire(import.meta.url);
const installedEntry = require.resolve('bkui-vue/package.json');
const bkuiVersion = require(path.join(root, 'package.json')).version;
const expectedVersion = require('../package.json').dependencies['bkui-vue'];
if (bkuiVersion !== expectedVersion || require(installedEntry).version !== expectedVersion) {
  throw new Error(`生成契约需要 bkui-vue ${expectedVersion}，源码版本为 ${bkuiVersion}，已安装版本为 ${require(installedEntry).version}`);
}
const installedModules = path.resolve(path.dirname(installedEntry), '..');
const lodashTypes = path.dirname(require.resolve('@types/lodash/package.json'));
options.paths = {
  ...options.paths,
  lodash: [path.join(lodashTypes, 'index.d.ts')],
  'lodash/*': [path.join(lodashTypes, '*')],
  '*': [path.join(installedModules, '*'), fileURLToPath(new URL('../node_modules/*', import.meta.url))],
};
const program = ts.createProgram([entry], { ...options, strictNullChecks: true });
const checker = program.getTypeChecker();
const source = program.getSourceFile(entry);
const components = {};
const definitions = {};
const seen = new Map();
// Imperative exports do not produce an inline Vue node.
const nonComponents = {
  Message: '消息通知函数', Notify: '通知函数', InfoBox: '弹窗服务函数',
  scrollbar: '依赖 DOM 容器的滚动条类', $bkPopover: '依赖目标元素的气泡服务函数',
};

function visit(node, fn) {
  fn(node);
  ts.forEachChild(node, child => visit(child, fn));
}
function member(node, name) {
  return node?.properties?.find(property => property.name?.getText()?.replace(/^['"]|['"]$/g, '') === name);
}
function fromSymbol(sym) {
  if (!sym) return;
  if (sym.flags & ts.SymbolFlags.Alias) sym = checker.getAliasedSymbol(sym);
  const decl = sym.valueDeclaration ?? sym.declarations?.[0];
  return decl?.initializer ?? (decl && ts.isExportAssignment(decl) ? decl.expression : undefined);
}
function unwrap(node, visited = new Set()) {
  if (!node || visited.has(node)) return node;
  visited.add(node);
  if (ts.isAsExpression(node) || ts.isTypeAssertionExpression(node) || ts.isParenthesizedExpression(node) || ts.isSatisfiesExpression(node)) return unwrap(node.expression, visited);
  if (ts.isIdentifier(node) || ts.isPropertyAccessExpression(node)) {
    const next = fromSymbol(checker.getSymbolAtLocation(ts.isIdentifier(node) ? node : node.name));
    if (next) return unwrap(next, visited);
  }
  return node;
}
function literal(input, seenNodes = new Set()) {
  const node = unwrap(input);
  if (!node || seenNodes.has(node)) return;
  const seen = new Set(seenNodes).add(node);
  if (ts.isStringLiteralLike(node)) return node.text;
  if (ts.isNumericLiteral(node)) return Number(node.text);
  if (node.kind === ts.SyntaxKind.TrueKeyword) return true;
  if (node.kind === ts.SyntaxKind.FalseKeyword) return false;
  if (node.kind === ts.SyntaxKind.NullKeyword) return null;
  if (ts.isPrefixUnaryExpression(node) && node.operator === ts.SyntaxKind.MinusToken && ts.isNumericLiteral(node.operand)) return -Number(node.operand.text);
  if (ts.isArrowFunction(node) || ts.isMethodDeclaration(node) || ts.isFunctionExpression(node)) return literal(node.body, seen);
  if (ts.isBlock(node) && node.statements.length===1 && ts.isReturnStatement(node.statements[0])) return literal(node.statements[0].expression,seen);
  if (ts.isElementAccessExpression(node)) {
    const obj=literal(node.expression,seen), key=literal(node.argumentExpression,seen);
    return obj && (typeof key==='string' || typeof key==='number') ? obj[key] : undefined;
  }
  if (ts.isArrayLiteralExpression(node)) {
    const values = node.elements.map(el => literal(el, seen));
    if (!values.includes(undefined)) return values;
  }
  if (ts.isObjectLiteralExpression(node)) {
    const result = {};
    for (const prop of node.properties) {
      if (!ts.isPropertyAssignment(prop)) return;
      const value = literal(prop.initializer, seen);
      if (value === undefined) return;
      result[prop.name.text] = value;
    }
    return result;
  }
}
function readDefault(node) {
  const prop = unwrap(node);
  if (!prop) return;
  if (ts.isObjectLiteralExpression(prop)) return literal(member(prop, 'default')?.initializer ?? member(prop, 'default'));
  if (ts.isCallExpression(prop)) {
    if (prop.expression.name?.text === 'def') return literal(prop.arguments[0]);
    if (prop.expression.name?.text === 'validate') return readDefault(prop.expression.expression);
  }
}

// Project simple numeric vue-types validators without executing component code.
function numericBounds(node, propSchema) {
  const n = unwrap(node);
  if (!n || propSchema.type !== 'number' || !ts.isCallExpression(n)) return;
  if (n.expression.name?.text === 'def') return numericBounds(n.expression.expression, propSchema);
  if (n.expression.name?.text !== 'validate') return;
  const fn = n.arguments[0];
  if (!fn || !ts.isArrowFunction(fn) || !fn.parameters[0]) return;
  const parameter = fn.parameters[0].name.getText();
  const ops = new Map([
    [ts.SyntaxKind.GreaterThanEqualsToken, 'minimum'], [ts.SyntaxKind.LessThanEqualsToken, 'maximum'],
    [ts.SyntaxKind.GreaterThanToken, 'exclusiveMinimum'], [ts.SyntaxKind.LessThanToken, 'exclusiveMaximum'],
  ]);
  function bounds(exp) {
    if (!ts.isBinaryExpression(exp)) return;
    if (exp.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken) {
      const left = bounds(exp.left), right = bounds(exp.right);
      return left && right && { ...left, ...right };
    }
    const op = ops.get(exp.operatorToken.kind), value = literal(exp.right);
    if (op && unwrap(exp.left)?.getText() === parameter && typeof value === 'number') return { [op]: value };
  }
  Object.assign(propSchema, bounds(fn.body));
}
const flags = ts.TypeFlags;
function alternatives(parts) {
  const unique = [...new Map(parts.filter(Boolean).map(s => [JSON.stringify(s), s])).values()];
  if (!unique.length) return;
  if (unique.some(s => !Object.keys(s).length)) return {};
  const literals = unique.filter(s => Object.hasOwn(s, 'const')).map(s => s.const);
  const options = unique.filter(s => !Object.hasOwn(s, 'const'));
  if (literals.length) {
    if (literals.includes(false) && literals.includes(true)) {
      options.push({ type: 'boolean' });
      for (let i = literals.length-1; i >= 0; i--) if (typeof literals[i] === 'boolean') literals.splice(i,1);
    }
    if (literals.length) options.push(literals.length === 1 ? { const: literals[0] } : { enum: literals });
  }
  return options.length === 1 ? options[0] : { anyOf: options };
}

// Keep only values that can be represented in JSON; functions, refs and browser-owned objects belong to the host.
function toSchema(type, ancestors = new Set()) {
  if (!type) return;
  if (type.flags & (flags.Any | flags.Unknown)) return {};
  if (type.flags & (flags.StringLiteral | flags.NumberLiteral)) return { const: type.value };
  if (type.flags & flags.BooleanLiteral) return { const: type.intrinsicName === 'true' };
  if (type.flags & (flags.String | flags.TemplateLiteral | flags.StringMapping)) return { type: 'string' };
  if (type.flags & flags.NumberLike) return { type: 'number' };
  if (type.flags & flags.Boolean) return { type: 'boolean' };
  if (type.flags & flags.Null) return { type: 'null' };
  if (type.isUnion()) return alternatives(type.types.map(t => toSchema(t, ancestors)));
  if (!(type.flags & (flags.Object | flags.Intersection | flags.NonPrimitive))) return;
  if (type.getCallSignatures().length || type.getConstructSignatures().length) return;
  const symbol = type.getSymbol();
  const name = symbol?.getName() ?? '';
  if (/^(?:VNode|VNodeArrayChildren|Ref|ShallowRef|ComputedRef|Component|DefineComponent|ComponentPublicInstance|CSSStyleDeclaration|Date|RegExp|Promise|Map|Set|File|Blob|Window|Document|Node|Element|Event|HTMLElement|MouseEvent|KeyboardEvent|CSSStyleSheet)$/.test(name)) return;
  if (symbol?.declarations?.some(d => /\/lib\.dom(?:\.iterable)?\.d\.ts$/.test(d.getSourceFile().fileName))) return;
  if (ancestors.has(type)) return { type: 'object' };
  const nested = new Set(ancestors).add(type);
  if (checker.isTupleType(type)) {
    const items = checker.getTypeArguments(type).map(t => toSchema(t,nested) ?? false);
    return { type: 'array', prefixItems: items, maxItems: items.length, minItems: type.target.minLength };
  }
  if (checker.isArrayType(type) || name === 'ReadonlyArray') {
    const items = toSchema(checker.getTypeArguments(type)[0], nested);
    return items === undefined ? undefined : { type: 'array', items };
  }
  if (name === 'CSSProperties') return { type: 'object', additionalProperties: { anyOf: [{type:'string'}, {type:'number'}] } };
  if (name === 'Function' || type.getBaseTypes?.()?.some(base=>base.symbol?.declarations?.some(d=>d.getSourceFile().fileName.endsWith('/lib.dom.d.ts')))) return;
  if (name === 'Object' || type.flags & flags.NonPrimitive) return { type: 'object' };
  const props = type.getProperties();
  const index = type.getStringIndexType();
  const result = { type: 'object' };
  if (!props.length && !index) return result;
  const fields = {};
  const required = [];
  for (const prop of props) {
    const decl = prop.valueDeclaration ?? prop.declarations?.[0];
    if (!decl || !ts.isIdentifierText(prop.name,ts.ScriptTarget.Latest) || prop.name.startsWith('__@')) continue;
    const t = checker.getTypeOfSymbolAtLocation(prop, decl);
    const schema = toSchema(t, nested);
    if (schema === undefined) continue;
    fields[prop.name] = schema;
    if (!(prop.flags & ts.SymbolFlags.Optional) && !(t.isUnion() && t.types.some(t=>t.flags & flags.Undefined))) required.push(prop.name);
  }
  return { ...result, ...(Object.keys(fields).length ? { properties: fields } : {}), ...(required.length ? { required } : {}), additionalProperties: index ? toSchema(index,nested) ?? false : false };
}

// vue-types infers all shape members in the output type. Only per-field isRequired marks
// an input member as required; arrayOf(shape(...).isRequired) only requires a non-null item.
function applyShapeOptions(input, schema) {
  const node = unwrap(input);
  if (!schema || !node) return;
  if (ts.isPropertyAccessExpression(node) && node.name.text === 'isRequired') {
    return applyShapeOptions(node.expression, schema);
  }
  if (!ts.isCallExpression(node)) return;
  const method = node.expression.name?.text;
  if (method === 'def' || method === 'validate') return applyShapeOptions(node.expression.expression, schema);
  if (method === 'arrayOf') return applyShapeOptions(node.arguments[0], schema.items);
  const shape = unwrap(node.arguments[0]);
  if (method !== 'shape' || !schema.properties || !shape || !ts.isObjectLiteralExpression(shape) || !shape.properties.length) return;
  const required = [];
  for (const field of shape.properties) {
    const key = field.name?.text;
    if (!key || !Object.hasOwn(schema.properties, key)) continue;
    const option = unwrap(field.initializer);
    const expression = option?.getText() ?? '';
    if (/^(?:PropTypes\.func|Function)(?:\.isRequired)?$/.test(expression)) {
      delete schema.properties[key];
      continue;
    }
    if (expression.endsWith('.isRequired')) required.push(key);
    applyShapeOptions(option, schema.properties[key]);
  }
  if (required.length) schema.required = required;
  else delete schema.required;
}

function getNames(type) {
  if (!type) return [];
  const parts = type.isUnion() ? type.types : [type];
  return parts.filter(x => x.flags & flags.StringLiteral).map(x => x.value);
}
function emittedNames(expression) {
  const node = unwrap(expression);
  if (!node) return [];
  if (ts.isObjectLiteralExpression(node)) return checker.getTypeAtLocation(node).getProperties().map(p => p.name);
  if (!ts.isArrayLiteralExpression(node)) return [];
  return node.elements.flatMap(el => {
    if (ts.isSpreadElement(el)) return emittedNames(el.expression);
    const val = literal(el);
    return typeof val === 'string' ? [val] : getNames(checker.getTypeAtLocation(el));
  });
}
function collectSlots(options) {
  const names = new Set();
  // Vue's SlotsType covers declared names. Most components instead read slots in setup/render.
  const declared = member(options,'slots')?.initializer;
  if (declared && ts.isAsExpression(declared) && ts.isTypeReferenceNode(declared.type)) {
    const slotType = declared.type.typeArguments?.[0];
    if (slotType) for (const prop of checker.getTypeFromTypeNode(slotType).getProperties()) names.add(prop.name);
  }
  const scanned = new Set();
  const componentDirectory = path.dirname(options.getSourceFile().fileName);
  function scan(node) {
    if (!node || scanned.has(node)) return;
    scanned.add(node);
    visit(node, n => {
      if (ts.isCallExpression(n)) {
        if (n.expression.getText() === 'renderSlot') {
          for (const slot of getNames(checker.getTypeAtLocation(n.arguments[1]))) names.add(slot);
        }
        // Table and other large components delegate slot rendering to their own composables.
        if (ts.isIdentifier(n.expression)) {
          let sym = checker.getSymbolAtLocation(n.expression);
          if (sym?.flags & ts.SymbolFlags.Alias) sym = checker.getAliasedSymbol(sym);
          const decl = sym?.valueDeclaration;
          if (decl && decl.getSourceFile().fileName.startsWith(componentDirectory+'/')
            && (ts.isFunctionDeclaration(decl) || ts.isExportAssignment(decl) || (decl.initializer && ts.isArrowFunction(decl.initializer)))) scan(decl);
        }
      }
      if (!(ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n))) return;
      if (!/(?:^|\.)(?:\$?slots)$/.test(n.expression.getText())) return;
      if (ts.isPropertyAccessExpression(n)) names.add(n.name.text);
      else {
        const keys = getNames(checker.getTypeAtLocation(n.argumentExpression));
        for (const slot of keys) names.add(slot);
        // Some slot names flow through an untyped local helper parameter (e.g. Transfer headers).
        if (!keys.length && ts.isIdentifier(n.argumentExpression)) {
          const param = checker.getSymbolAtLocation(n.argumentExpression)?.valueDeclaration;
          const func = param && ts.isParameter(param) && param.parent;
          if (func && ts.isVariableDeclaration(func.parent)) {
            const callee = checker.getSymbolAtLocation(func.parent.name);
            const index = func.parameters.indexOf(param);
            visit(options, call => {
              if (ts.isCallExpression(call) && checker.getSymbolAtLocation(call.expression) === callee && call.arguments[index]) {
                for (const slot of getNames(checker.getTypeAtLocation(call.arguments[index]))) names.add(slot);
              }
            });
          }
        }
      }
    });
  }
  scan(options);
  return [...names].filter(x=>x!=='value').sort();
}
const nav = {};
const route = ts.createSourceFile('router.ts',fs.readFileSync(path.join(root,'site/router/index.ts'),'utf8'),ts.ScriptTarget.Latest,true);
visit(route,node => {
  if (!ts.isObjectLiteralExpression(node)) return;
  const text = literal(member(node,'navName')?.initializer);
  if (typeof text === 'string') nav[text.split(' ')[0].toLowerCase()] = text;
});
function schemaForProps(call, options) {
  const propField = member(options, 'props');
  const node = propField && (ts.isShorthandPropertyAssignment(propField) ? fromSymbol(checker.getShorthandAssignmentValueSymbol(propField)) : propField.initializer);
  const props = {};
  const required = [];
  const host = [];
  const requiredHost = [];
  if (!node) return { props, required, host, requiredHost };
  const instance = checker.getTypeAtLocation(call).getConstructSignatures()[0]?.getReturnType();
  const publicProps = instance?.getProperty('$props');
  const publicType = publicProps && checker.getTypeOfSymbolAtLocation(publicProps,call);
  const declaredProps = checker.getTypeAtLocation(node);
  if (declaredProps.flags & (flags.Any | flags.Unknown)) {
    throw new Error(`无法从源码解析 props 声明：${call.getSourceFile().fileName}`);
  }
  for (const prop of declaredProps.getProperties()) {
    const decl = prop.valueDeclaration ?? prop.declarations?.[0];
    if (!decl) continue;
    const option = decl.initializer;
    const vueProp = publicType?.getProperty(prop.name);
    if (!vueProp) throw Error('无法解析组件属性 '+prop.name+' @ '+call.getSourceFile().fileName);
    const type = checker.getTypeOfSymbolAtLocation(vueProp,call);
    // CodeDiff calls hljs.highlightElement(). Its declared type is any, but the value is a host library.
    const schema = call.getSourceFile().fileName.endsWith('/code-diff/src/code-diff.tsx') && prop.name === 'hljs' ? undefined : toSchema(type);
    const actual = unwrap(option);
    const isRequired = actual && ((ts.isObjectLiteralExpression(actual) && literal(member(actual,'required')?.initializer) === true) || actual.getText().endsWith('.isRequired'));
    if (schema === undefined) {
      host.push(prop.name);
      if (isRequired) requiredHost.push(prop.name);
      continue;
    }
    applyShapeOptions(option, schema);
    numericBounds(option, schema);
    const defaultValue = readDefault(option);
    const field = defaultValue === null && Object.keys(schema).length
      ? { anyOf: [schema, {type:'null'}] } : schema;
    if (defaultValue !== undefined) field.default = defaultValue;
    const description = ts.displayPartsToString(prop.getDocumentationComment(checker));
    if (description) field.description = description;
    props[prop.name] = field;
    if (isRequired) required.push(prop.name);
  }
  return {props, required, host, requiredHost};
}
function readComponent(symbolPath,expr) {
  const call = unwrap(expr);
  if (!call || !ts.isCallExpression(call)) throw Error('找不到组件定义 '+symbolPath.join('.'));
  const factory = call.expression.getText();
  if (factory === 'withInstall' || factory === 'withInstallProps') {
    readComponent(symbolPath,call.arguments[0]);
    const children = unwrap(call.arguments[1]);
    if (children && ts.isObjectLiteralExpression(children) && literal(call.arguments[2]) !== true) {
      for (const child of children.properties) {
        const sym = ts.isShorthandPropertyAssignment(child) ? checker.getShorthandAssignmentValueSymbol(child) : undefined;
        readComponent([...symbolPath, child.name.text],sym ? fromSymbol(sym) : child.initializer);
      }
    }
    return;
  }
  if (!['defineComponent','defineComponentX'].includes(factory)) throw Error('未知组件工厂 '+symbolPath.join('.')+' '+factory);
  const name = symbolPath.join('.');
  // Top-level reexports such as ImagePreview and Image.ImagePreview resolve to the same source node.
  if (seen.has(call)) {
    const previous = seen.get(call);
    if (symbolPath.length >= previous.length) {
      (components['bk.'+previous.join('.')].exportAliases ??= []).push(symbolPath);
      return;
    }
    delete components['bk.'+previous.join('.')];
    delete definitions[previous.join('.')];
  }
  const alias = seen.get(call);
  seen.set(call,symbolPath);
  const options = unwrap(call.arguments[0]);
  const {props,required,host,requiredHost} = schemaForProps(call,options);
  const emits = member(options,'emits')?.initializer;
  const events = new Set(emittedNames(emits));
  visit(options,n => {
    if (ts.isCallExpression(n) && /(?:^|\.)(?:\$?emit)$/.test(n.expression.getText()) && n.arguments.length) {
      const value = literal(n.arguments[0]);
      if (typeof value === 'string') events.add(value);
    }
  });
  const native = literal(member(options,'name')?.initializer) ?? symbolPath.at(-1);
  const titles = {
    CodeDiff:'代码差异比较', ConfigProvider:'全局配置', Container:'栅格布局', Dropdown:'下拉菜单',
    ImagePreview:'图片预览', ImagePreviewGroup:'图片预览组', Modal:'模态框', Popover2:'Popover 的迁移提示组件',
    ResizeLayout:'可调整大小的布局', VirtualRender:'虚拟渲染',
  };
  const title = titles[native] ?? titles[symbolPath[0]] ?? nav[native.toLowerCase()] ?? nav[symbolPath[0].toLowerCase()] ?? symbolPath[0];
  components['bk.'+name] = {
    description: symbolPath.length > 1 ? title+' / '+native : title,
    props:'#/$defs/'+name, slots:collectSlots(options),events:[...events].sort(),
    exportPath:symbolPath,...(alias ? {exportAliases:[alias]} : {}),...(name==='Steps' ? {slotPatterns:['^[1-9][0-9]*$']} : {}),...(requiredHost.length ? {requiredHostProps:requiredHost.sort()} : {}),...(host.length ? {hostProps:host.sort()} : {}),
  };
  definitions[name] = {type:'object',properties:props,additionalProperties:false,...(required.length ? {required} : {})};
}
for (const s of checker.getExportsOfModule(checker.getSymbolAtLocation(source))) {
  if (Object.hasOwn(nonComponents,s.name)) continue;
  const actual=checker.getAliasedSymbol(s);
  if (!(actual.flags & ts.SymbolFlags.Value)) continue;
  readComponent([s.name],fromSymbol(actual));
}
// 公共 JSON 与消息中的实际可用组件边界一致，宿主提供其余能力。
applyComponentContract(components, definitions);
const catalog = { id: 'chat-x', version: '1', bkuiVersion, components, actions: {}, nonComponents };
const schemas = {
  $schema:'https://json-schema.org/draft/2020-12/schema',title:'chat-x 基础组件',
  oneOf:Object.entries(components).map(([name,d])=>({
    type:'object',properties:{type:{const:name},props:{$ref:d.props}},required:['type','props'],additionalProperties:false,
  })),
  $defs:definitions,
};
if (!option) fs.mkdirSync(target, { recursive: true });
for (const [file,doc] of [['catalog.json',catalog],['components.schema.json',schemas]]) {
  const json = JSON.stringify(doc,null,2)+'\n';
  const dest = path.join(target,file);
  if (option === '--check') {
    if (fs.readFileSync(dest,'utf8')!==json) throw Error(file+' 与源码不一致，请重新生成');
  } else fs.writeFileSync(dest,json);
}
console.log('组件 '+Object.keys(components).length+'，程序式 API '+Object.keys(nonComponents).length);
