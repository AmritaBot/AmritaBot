import { useState, type FormEvent } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import type { McpServer, McpServerInput, McpServersData } from "@/lib/types";
import {
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
  Input,
  Switch,
  DataTable,
  type Column,
} from "@amrita-constant/ambot-ui";
const base = "/api/chat/mcp/servers",
  queryKey = ["chat-mcp"];
const transports = {
  auto: "自动识别",
  stdio: "标准输入输出 (stdio)",
  sse: "SSE",
  streamable: "流式 HTTP",
};
const labels = { env: "环境变量", headers: "请求头", auth: "身份验证" };
type Field = keyof typeof labels;
const fields = Object.keys(labels) as Field[];
const selectClass = "h-9 rounded-md border bg-background px-2 w-full";
function Secret({ field, configured }: { field: Field; configured: boolean }) {
  const [mode, setMode] = useState("keep");
  const [rows, setRows] = useState([0]);
  return (
    <div className="space-y-2">
      <label className="grid grid-cols-2 items-center">
        {labels[field]}
        <select
          name={field}
          className={selectClass}
          value={mode}
          onChange={(e) => setMode(e.target.value)}
        >
          <option value="keep">
            {configured ? "已配置 · 保留原值" : "未配置"}
          </option>
          {field === "auth" ? (
            <>
              <option value="token">Bearer 令牌</option>
              <option value="basic">Basic 认证</option>
            </>
          ) : (
            <option value="replace">{configured ? "替换全部" : "设置"}</option>
          )}
          {configured && <option value="clear">清空</option>}
        </select>
      </label>
      {mode === "replace" && (
        <>
          {rows.map((id) => (
            <div key={id} className="flex gap-2">
              <Input
                required
                name={field + "Key"}
                placeholder="名称"
                aria-label={labels[field] + "名称"}
              />
              <Input
                name={field + "Value"}
                type="password"
                autoComplete="new-password"
                placeholder="值"
                aria-label={labels[field] + "值"}
              />
              <Button
                type="button"
                variant="outline"
                disabled={rows.length === 1}
                onClick={() => setRows(rows.filter((i) => i !== id))}
              >
                移除
              </Button>
            </div>
          ))}
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setRows([...rows, Math.max(...rows) + 1])}
          >
            添加一行
          </Button>
        </>
      )}
      {mode === "basic" && (
        <Input required name="user" aria-label="用户名" placeholder="用户名" />
      )}
      {(mode === "basic" || mode === "token") && (
        <Input
          key={mode}
          required
          name="secret"
          type="password"
          autoComplete="new-password"
          aria-label="凭据"
          placeholder={mode === "basic" ? "密码" : "令牌（不含 Bearer 前缀）"}
        />
      )}
    </div>
  );
}
function parseSpec(
  form: FormData,
  transport: McpServerInput["transport"],
  old?: McpServer["spec"],
) {
  const text = (key: string) => String(form.get(key) ?? "").trim();
  const spec: McpServerInput = {
    name: text("name"),
    transport,
    command: text("command") || null,
    cwd: text("cwd") || null,
    args: form.get("args") ? String(form.get("args")).split("\n") : [],
    url: text("url") || null,
    clear_url_params: form.has("clear_url_params"),
    connection_ttl: Number(text("ttl")),
    timeout: text("timeout") ? Number(text("timeout")) : null,
    verify: text("verify") ? text("verify") === "true" : null,
  };
  if (!spec.name || !(spec.command || spec.url))
    throw Error("请填写名称与连接目标");
  if (spec.timeout != null && spec.timeout <= 0) throw Error("超时必须大于 0");
  if (spec.url && !/^(?:\$\{\w+\}|\{\{\w+\}\})$/.test(spec.url)) {
    const url = URL.canParse(spec.url) ? new URL(spec.url) : null;
    if (
      !url ||
      !["http:", "https:"].includes(url.protocol) ||
      url.username ||
      url.password
    )
      throw Error("请输入不含用户名和密码的 HTTP 或 HTTPS 地址");
  }
  const changed =
    old &&
    (spec.clear_url_params ||
      (old.command || null) !== spec.command ||
      (old.url || null) !== spec.url ||
      (old.cwd || null) !== spec.cwd ||
      JSON.stringify(old.args ?? []) !== JSON.stringify(spec.args));
  for (const field of fields) {
    const mode = text(field);
    if (!mode || mode === "keep") {
      if (changed && old[`has_${field}`])
        throw Error("连接目标有变化，请重新填写或清空" + labels[field]);
      continue;
    }
    if (mode === "clear") {
      spec[field] = null;
      continue;
    }
    if (field === "auth") {
      if (!text("secret")) throw Error("请填写凭据");
      spec.auth =
        mode === "basic"
          ? [text("user"), String(form.get("secret"))]
          : text("secret");
      continue;
    }
    const names = new Set<string>();
    const values = form.getAll(field + "Value");
    spec[field] = Object.fromEntries(
      form.getAll(field + "Key").map((k, i) => {
        const key = String(k).trim();
        const norm = field === "headers" ? key.toLowerCase() : key;
        if (!key || names.has(norm) || key.includes("="))
          throw Error(labels[field] + "名称不能为空、重复或包含等号");
        names.add(norm);
        return [key, String(values[i])];
      }),
    );
  }
  return spec;
}
function Editor({
  server,
  close,
  refresh,
}: {
  server?: McpServer;
  close: () => void;
  refresh: () => Promise<void>;
}) {
  const old = server?.spec;
  const [transport, setTransport] = useState(old?.transport ?? "auto");
  const [autoLocal, setAutoLocal] = useState(!old?.url);
  const local = transport === "stdio" || (transport === "auto" && autoLocal);
  const [saving, setSaving] = useState(false),
    [error, setError] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    let spec: McpServerInput;
    try {
      spec = parseSpec(new FormData(event.currentTarget), transport, old);
    } catch (e) {
      setError((e as Error).message);
      return;
    }
    setSaving(true);
    setError("");
    // 凭据只用于本次请求，避免写入变更缓存。
    try {
      await api.post(
        server ? base + "/" + encodeURIComponent(server.id) : base,
        { spec, revision: server?.revision },
      );
      close();
      toast.success("服务器配置已保存");
    } catch (e) {
      setError(
        e instanceof ApiError && e.code === 409
          ? e.message
          : "保存失败，请检查名称是否重复、连接参数和凭据是否有效。",
      );
      setSaving(false);
    } finally {
      await refresh();
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !saving) close();
      }}
    >
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{server ? "编辑" : "添加"} MCP 服务器</DialogTitle>
        </DialogHeader>
        <form
          autoComplete="off"
          onSubmit={submit}
          className="space-y-4 text-sm"
        >
          <fieldset
            disabled={saving}
            className="grid min-w-0 gap-3 sm:grid-cols-2"
          >
            <label>
              名称
              <Input
                required
                name="name"
                defaultValue={old?.name}
                placeholder="如：文档检索"
              />
            </label>
            <label>
              传输方式
              <select
                className={selectClass}
                value={transport}
                onChange={(e) =>
                  setTransport(e.target.value as McpServerInput["transport"])
                }
              >
                {Object.entries(transports).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            {transport === "auto" && (
              <label className="sm:col-span-2">
                连接目标
                <select
                  className={selectClass}
                  value={autoLocal ? "local" : "remote"}
                  onChange={(e) => setAutoLocal(e.target.value === "local")}
                >
                  <option value="local">本地命令</option>
                  <option value="remote">远程地址</option>
                </select>
              </label>
            )}
            <div hidden={!local} className="space-y-3 sm:col-span-2">
              <label className="block">
                启动命令
                <Input
                  required
                  disabled={!local}
                  name="command"
                  defaultValue={old?.command ?? ""}
                  placeholder="如：python（参数在下方填写）"
                />
              </label>
              <label className="block">
                命令参数（每行一个，保留空格）
                <textarea
                  disabled={!local}
                  name="args"
                  rows={3}
                  defaultValue={old?.args?.join("\n")}
                  placeholder="/path/to/server.py"
                  className="block w-full rounded-md border bg-background p-2 font-mono"
                />
              </label>
              <label className="block">
                工作目录（可选）
                <Input
                  disabled={!local}
                  name="cwd"
                  defaultValue={old?.cwd ?? ""}
                />
              </label>
            </div>
            <div hidden={local} className="space-y-3 sm:col-span-2">
              <label className="block">
                服务地址
                <Input
                  disabled={local}
                  required
                  type="text"
                  name="url"
                  defaultValue={old?.url ?? ""}
                  placeholder="https://example.com/mcp"
                />
              </label>
              {old?.has_url_params && (
                <label className="block text-muted-foreground">
                  <input
                    type="checkbox"
                    disabled={local}
                    name="clear_url_params"
                  />{" "}
                  清除原地址的隐藏参数（地址不变时默认保留）
                </label>
              )}
              <label className="block">
                TLS 证书校验
                <select
                  disabled={local}
                  name="verify"
                  className={selectClass}
                  defaultValue={String(old?.verify ?? "")}
                >
                  <option value="">使用默认设置</option>
                  <option value="true">开启</option>
                  <option value="false">关闭（不安全）</option>
                </select>
              </label>
            </div>
            <label>
              空闲保留时间（秒）
              <Input
                name="ttl"
                required
                type="number"
                min={-1}
                defaultValue={old?.connection_ttl ?? 60}
              />
              <span className="text-muted-foreground">-1 表示常驻连接</span>
            </label>
            <label>
              请求超时（秒）
              <Input
                name="timeout"
                type="number"
                min={0}
                step="any"
                placeholder="使用默认值"
                defaultValue={old?.timeout ?? ""}
              />
            </label>
            <div className="space-y-3 border-t pt-3 sm:col-span-2">
              <p className="text-muted-foreground">
                请仅使用可信命令或地址。凭据不会回显，请勿写入命令参数或地址。更改目标时需重新填写或清空原有凭据。
              </p>
              {fields.map(
                (field) =>
                  (old?.[`has_${field}`] || local === (field === "env")) && (
                    <Secret
                      key={field}
                      field={field}
                      configured={!!old?.[`has_${field}`]}
                    />
                  ),
              )}
            </div>
          </fieldset>
          {error && (
            <p role="alert" className="text-destructive">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={saving}
              onClick={close}
            >
              取消
            </Button>
            <Button type="submit" disabled={saving}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
export function McpPage() {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey });
  const [editing, setEditing] = useState<McpServer | "new" | null>(null);
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey,
    queryFn: () => api.get<McpServersData>(base),
  });
  const config = data?.data;
  const action = useMutation({
    mutationFn: ({ path, enabled }: { path: string; enabled?: boolean }) =>
      api.post(path, enabled === undefined ? undefined : { enabled }),
    onSuccess: (res) => toast.success(res.message),
    onError: (e: Error) => toast.error(e.message),
    onSettled: refresh,
  });
  const busy = action.isPending || !config || isError;
  const columns: Column<McpServer>[] = [
    { key: "name", header: "名称", render: (s) => s.spec.name },
    {
      key: "transport",
      header: "传输方式",
      render: (s) => transports[s.spec.transport],
    },
    { key: "tools_count", header: "工具数", render: (s) => s.tools_count },
    {
      key: "status",
      header: "状态",
      render: (s) => (
        <>
          <span
            className={
              s.status === "connected"
                ? "text-green-600"
                : "text-muted-foreground"
            }
          >
            {
              {
                connected: "已连接",
                disconnected: "未连接",
                disabled: "已禁用",
              }[s.status]
            }
          </span>
          {s.error && (
            <p className="max-w-xs whitespace-normal break-all text-xs text-destructive">
              {s.error}
            </p>
          )}
        </>
      ),
    },
    {
      key: "actions",
      header: "操作",
      render: (s) => (
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => setEditing(s)}
          >
            编辑
          </Button>
          <Button
            size="sm"
            variant="destructive"
            disabled={busy}
            onClick={() => {
              if (
                window.confirm(
                  "确定删除服务器「" +
                    s.spec.name +
                    "」及其凭据？此操作不可撤销。",
                )
              )
                action.mutate({
                  path: base + "/" + encodeURIComponent(s.id) + "/delete",
                });
            }}
          >
            删除
          </Button>
        </div>
      ),
    },
  ];
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">MCP 服务器</h1>
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-sm">
            <Switch
              checked={config?.enabled ?? false}
              disabled={busy}
              onCheckedChange={(enabled) =>
                action.mutate({ path: "/api/chat/mcp/settings", enabled })
              }
            />
            启用 MCP
          </label>
          <Button
            variant="outline"
            disabled={busy || !config?.enabled}
            onClick={() => action.mutate({ path: base + "/actions/reload" })}
          >
            重载全部
          </Button>
          <Button disabled={busy} onClick={() => setEditing("new")}>
            添加服务器
          </Button>
        </div>
      </div>
      {editing && (
        <Editor
          server={editing === "new" ? undefined : editing}
          close={() => setEditing(null)}
          refresh={refresh}
        />
      )}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">服务器列表</CardTitle>
          {config && !config.enabled && (
            <p className="text-sm text-muted-foreground">
              MCP 已关闭，仍可管理配置，启用后再连接。
            </p>
          )}
        </CardHeader>
        <CardContent>
          {isError ? (
            <Button variant="outline" onClick={() => void refetch()}>
              加载失败，点击重试
            </Button>
          ) : (
            <DataTable
              columns={columns}
              data={config?.servers ?? []}
              loading={isLoading}
              emptyText="没有配置 MCP 服务器"
            />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
