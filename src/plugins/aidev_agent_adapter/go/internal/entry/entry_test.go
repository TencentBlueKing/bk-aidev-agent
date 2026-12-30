package entry

import (
	"io"
	"os"
	"runtime"
	"testing"
)

func TestOpenClawSandboxGuard(t *testing.T) {
	cwd, e := os.Getwd()
	if e != nil {
		t.Fatal(e)
	}
	if runtime.GOOS == "linux" && (cwd == "/opt/adapter" || cwd == "/app/workspace") {
		t.Fatal("unexpected sandbox cwd in unit test")
	}
	for _, resident := range []bool{false, true} {
		if e := Serve(config{Engine: "openclaw"}, "", resident, io.Discard); e == nil || e.Error() != "OpenClaw requires the sandbox image entrypoint" {
			t.Fatal("outside sandbox")
		}
	}
}

func TestConfigSourceMatchesSettings(t *testing.T) {
	t.Setenv("AIDEV_ACCESS_TOKEN", "test")
	const base = `{"agent_app_code":"app","agent_code":"agent","tenant_id":"tenant","version":"v1","engine":"pi","root":"/app/test","endpoint":"https://example.invalid","mounted_storage":true`
	for _, suffix := range []string{"", `,"config_source":"agent_info"`, `,"config_source":""`, `,"config_source":null`, `,"config_source":"preview"`} {
		t.Setenv("AIDEV_ADAPTER_CONFIG", base+suffix+"}")
		c, err := Load("")
		if suffix == "" || suffix == `,"config_source":"agent_info"` {
			if err != nil || c.Source != "agent_info" || !c.Persistent() {
				t.Fatal("missing default")
			}
		} else if err == nil {
			t.Fatal("accepted unknown config source")
		}
	}
}
