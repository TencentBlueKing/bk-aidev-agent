// 可访问页面元素、透传 Vue 参数或发起请求的配置由宿主提供。
const hostFields = {
  'bk.Affix': ['target'],
  'bk.Backtop': ['target'],
  'bk.Breadcrumb.Item': ['to'],
  'bk.Cascader.CascaderPanel': ['store'],
  'bk.ConfigProvider': ['locale', 'prefix'],
  'bk.Form': ['rules'],
  'bk.Form.FormItem': ['rules'],
  'bk.Popover': ['allowHtml', 'target', 'boundary', 'reference', 'floatingReference', 'modifiers'],
  'bk.OverflowTitle': ['boundary'],
  'bk.Upload': ['url', 'method', 'headers', 'header', 'files', 'data', 'formDataAttributes', 'withCredentials', 'sliceUpload', 'sliceUrl', 'mergeUrl'],
  'bk.VirtualRender': ['renderAs'],
};

// URL 可使用相对路径或 HTTP(S)，排除控制字符和反斜线。
const urlChars = String.raw`[^\s\u0000-\u001f\u007f\\]+`;
const resourceUrl = { type: 'string', pattern: String.raw`^(?:https?://${urlChars}|(?!//)(?![a-zA-Z][a-zA-Z0-9+.\-]*:)${urlChars})$` };
// 轮播组件将图片地址插入 CSS url(...)，括号和引号需使用百分号编码。
const cssImageUrl = { ...resourceUrl, pattern: `^(?!.*[()'"])${resourceUrl.pattern.slice(1)}` };
const slideItems = {
  type: 'object',
  properties: { url: cssImageUrl, link: resourceUrl, color: { type: 'string' }, class: { type: 'string' } },
  additionalProperties: false,
};
const previewItems = {
  anyOf: [
    resourceUrl,
    {
      type: 'object',
      properties: {
        url: resourceUrl, thumbnailUrl: resourceUrl, downloadUrl: resourceUrl,
        name: { type: 'string' }, width: { type: 'number' }, resolution: { type: 'string' },
      },
      required: ['url'],
      additionalProperties: false,
    },
  ],
};
const fieldRules = {
  'bk.Link': { href: resourceUrl },
  'bk.Image': { src: resourceUrl },
  'bk.CodeDiff': { language: { type: 'string', pattern: '^[a-zA-Z][a-zA-Z0-9_-]*$' } },
  'bk.Progress': { fixed: { type: 'integer' } },
  'bk.AnimateNumber': { digits: { type: 'integer', minimum: 0, maximum: 100 } },
  'bk.Input': { precision: { type: 'integer' } },
  'bk.ImagePreview': { images: { items: previewItems } },
  'bk.Swiper': { list: { items: slideItems }, pics: { items: slideItems } },
};

/** 将组件源码的属性声明转成 chat-x 接受的 JSON。Agent 和 Vue 从同一份产物读取规则。 */
export function applyComponentContract(components, definitions) {
  for (const [name, entry] of Object.entries(components)) {
    const schema = definitions[entry.props.slice('#/$defs/'.length)];
    const host = new Set(entry.hostProps);
    for (const [key, field] of Object.entries(schema.properties)) {
      if (host.has(key) || hostFields[name]?.includes(key) || /(?:Options|Props|Config|Style|Styles|Attrs)$/.test(key)) {
        host.add(key);
        delete schema.properties[key];
        continue;
      }
      const rule = fieldRules[name]?.[key];
      if (rule) {
        Object.assign(field, rule);
        // 原生空地址表示未指定资源。在 spec 中省略这个属性即可。
        if (rule === resourceUrl && field.default === '') delete field.default;
      }
    }
    if (host.size) entry.hostProps = [...host].sort();
    if (schema.required) {
      schema.required = schema.required.filter(key => !host.has(key));
      if (!schema.required.length) delete schema.required;
    }
  }
}
