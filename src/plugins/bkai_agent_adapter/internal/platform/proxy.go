package platform

import (
	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/telemetry"
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Each stdio process gets its own loopback listener and temporary profile.
// The local bearer cannot be used to authenticate to the platform.
type ModelProxy struct {
	hermesCatalog  hermesCatalog
	hermesUpdate   func(object) error
	listener       net.Listener
	scope          *GatewayScope
	capture        bool
	discovery      *telemetry.DiscoveryTracker
	pendingGateway map[*http.Request]context.CancelFunc
	turns          map[*ModelProxy]struct{}
	requireHint    bool
	observer       func([]object)
	selected       string
	framework      string
	state          string
	parent         string
	registry       piRegistry
	hermes         *hermesHome

	handlers sync.WaitGroup
	closing  bool
	gate     sync.Mutex
	idle     bool
	requests int
	posts    sync.Map
	route    *modelRoute
	routes   map[string]destination
	builtin  *builtinServer
	host     string
	client   *http.Client
	server   *http.Server
	key, dir string
	session  atomic.Value
	cancel   context.CancelFunc
}

type turnState struct{}
type turnParent struct{}

func (p *ModelProxy) BindState(state string) { p.gate.Lock(); p.state = state; p.gate.Unlock() }

func injectParent(req *http.Request) {
	if parent, ok := req.Context().Value(turnParent{}).(string); ok && parent != "" {
		req.Header.Set("Traceparent", parent)
		if state, _ := req.Context().Value(turnState{}).(string); state != "" {
			req.Header.Set("Tracestate", state)
		}
	}
}
func (p *ModelProxy) Bind(session string)              { p.BindTrace(session, "") }
func (p *ModelProxy) BindTrace(session, parent string) { p.BindTurn(session, parent, "") }
func (p *ModelProxy) BindTurn(session, parent, framework string) {
	p.BindModel(session, parent, framework, "")
}
func (p *ModelProxy) BindModel(session, parent, framework, selected string) {

	p.gate.Lock()
	defer p.gate.Unlock()
	p.observer = nil
	p.hermesUpdate = nil
	p.capture = false
	p.selected = selected
	p.state = ""
	p.parent = parent
	p.framework = framework
	if p.hermes != nil {
		p.hermes.affinity.bind(session)
	}
	p.session.Store(session)
}
func (p *ModelProxy) ObserveModels(fn func([]object)) { p.ObserveTraffic(fn, false) }
func (p *ModelProxy) ObserveTraffic(fn func([]object), capture bool) {
	p.gate.Lock()
	defer p.gate.Unlock()
	p.observer = fn
	p.capture = capture
}
func (p *ModelProxy) Close() {
	p.gate.Lock()
	p.closing = true
	p.gate.Unlock()
	p.EndPrompt()
	p.cancel()
	p.server.Close()
	p.handlers.Wait()
	p.client.CloseIdleConnections()
	if p.hermes != nil {
		p.hermes.release()
	}
	if p.dir != "" {
		os.RemoveAll(p.dir)
	}
}

func (s Snapshot) StartProxy(ctx context.Context) (Snapshot, *ModelProxy, error) {
	return s.StartProxyFor(ctx, ctx)
}

// A persistent listener outlives the launching turn. Acquisition of the
// exclusive runtime home must still honor that turn’s deadline.
func (s Snapshot) StartProxyFor(ctx, acquire context.Context) (Snapshot, *ModelProxy, error) {
	return s.StartProxyOn(ctx, acquire, nil)
}

// StartProxyOn consumes the inherited model listener even if setup fails.
func (s Snapshot) StartProxyOn(ctx, acquire context.Context, ln net.Listener) (Snapshot, *ModelProxy, error) {
	return s.startProxy(ctx, acquire, ln, nil)
}
func (s Snapshot) startProxy(ctx, acquire context.Context, ln net.Listener, incoming *isolation.Handoff) (Snapshot, *ModelProxy, error) {
	transferred := false
	defer func() {
		if !transferred && ln != nil {
			ln.Close()
		}
	}()
	r := s.route
	if r == nil || (r.config.Engine == "opencode" && !r.config.Mounted && r.model == "" && len(r.mcp) == 0 && r.builtin == nil) {
		return s, nil, nil
	}
	if !r.config.Supported() || (r.model != "" && r.endpoint == "") {
		return s, nil, invalid
	}
	if err := r.config.prepareState(); err != nil {
		return s, nil, err
	}
	var key [32]byte
	if _, err := rand.Read(key[:]); err != nil {
		return s, nil, err
	}
	if ln == nil {
		var err error
		ln, err = net.Listen("tcp4", "127.0.0.1:0")
		if err != nil {
			return s, nil, err
		}
	}
	var dir string
	var err error
	if incoming != nil {
		dir = incoming.Path
	} else {
		dir, err = os.MkdirTemp(r.config.Root, "."+r.config.Engine+"-")
	}
	if err != nil {
		return s, nil, err
	}
	p := &ModelProxy{discovery: s.discovery, route: r, client: r.client(0), key: hex.EncodeToString(key[:]), dir: dir}
	p.client.Transport = idleTransport{p.client.Transport, 300 * time.Second}
	ctx, p.cancel = context.WithCancel(ctx)
	p.server = &http.Server{Handler: p, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 30 * time.Second, IdleTimeout: 30 * time.Second, BaseContext: func(net.Listener) context.Context { return ctx }}
	p.listener = ln
	p.host = ln.Addr().String()
	if r.config.Engine == "hermes" {
		if incoming != nil {
			p.dir = "" // No cleanup authority until the pinned profile and home are verified.
			err = p.restoreHermes(acquire, &s, incoming)
		} else {
			err = p.prepareHermes(acquire, &s)
		}
	} else if r.config.Engine == "pi" {
		err = p.preparePi(&s)
	} else if r.config.Engine == "openclaw" {
		err = p.prepareOpenClaw(&s)
	} else {
		err = p.prepareOpenCode(&s)
	}
	if err != nil {
		p.Close()
		return s, nil, err
	}
	transferred = true
	go p.server.Serve(ln)
	return s, p, nil
}

// Discovery and SSE are listener-scoped. Only active turn traffic prevents reuse.
func (p *ModelProxy) Park() bool {
	p.gate.Lock()
	defer p.gate.Unlock()
	p.idle = true
	return p.requests == 0 && !p.active()
}

func (p *ModelProxy) Resume(snap Snapshot) bool {
	p.gate.Lock()
	defer p.gate.Unlock()
	if p.route != snap.route || snap.route == nil || !p.idle || p.requests != 0 || p.active() {
		return false
	}
	if p.hermes != nil && !p.hermes.intact(snap) {
		return false
	}
	if p.builtin != nil && p.builtin.refs != nil {
		s := p.builtin.refs
		s.mu.Lock()
		defer s.mu.Unlock()
		if s.emit != nil || s.pending != 0 || s.failure != nil {
			return false
		}
		s.key = ""
		s.numbers = nil
	}
	p.idle = false
	return true
}

func (p *ModelProxy) ServeHTTP(w http.ResponseWriter, req *http.Request) {
	var proof string
	if p.scope != nil && req.Method == http.MethodPost {
		_, route := p.routes[req.URL.Path]
		_, post := p.posts.Load(req.URL.Path)
		if route || post {
			var err error
			req, proof, err = scopedRequest(req)
			if err != nil {
				w.WriteHeader(http.StatusForbidden)
				return
			}
		}
	}
	p.gate.Lock()
	if p.closing {
		p.gate.Unlock()
		w.WriteHeader(503)
		return
	}
	_, route := p.routes[req.URL.Path]
	_, post := p.posts.Load(req.URL.Path)
	discovery := p.route.config.Engine == "openclaw" && (route || post)
	background := discovery && (req.Method == "GET" || discoveryOnly(req))
	if p.idle && !(p.route.config.Engine == "openclaw" && discovery) {
		p.gate.Unlock()
		if p.route.config.Engine == "openclaw" && req.URL.Path == "/v1/chat/completions" {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		w.WriteHeader(http.StatusForbidden)
		return
	}
	p.handlers.Add(1)
	defer p.handlers.Done()
	if !background {
		p.requests++
	}
	update := p.hermesUpdate
	binding := p.resolveLocked(req.Header, proof)
	if proof != "" && (p.idle || binding.session == "") {
		if !background {
			p.requests--
		}
		p.gate.Unlock()
		w.WriteHeader(http.StatusForbidden)
		return
	}
	framework, selected, observer := binding.framework, binding.selected, binding.observer
	session := binding.session
	if p.turns != nil {
		// Only POST calls carry turn privileges. Keep discovery streams
		// alive independently of the turn that opened them.
		if !background && binding.turn != nil && req.Method == http.MethodPost {
			ctx, cancel := context.WithCancel(req.Context())
			owner, original := binding.turn, req
			if owner.pendingGateway == nil {
				owner.pendingGateway = make(map[*http.Request]context.CancelFunc)
			}
			owner.pendingGateway[original] = cancel
			defer func() {
				cancel()
				p.gate.Lock()
				delete(owner.pendingGateway, original)
				p.gate.Unlock()
			}()
			req = req.WithContext(ctx)
		}
		req = req.WithContext(context.WithValue(req.Context(), gatewayRequest{}, binding))
		if session == "" && req.URL.Path == "/v1/chat/completions" {
			if !background {
				p.requests--
			}
			p.gate.Unlock()
			w.WriteHeader(http.StatusBadRequest)
			return
		}
	}
	if binding.parent != "" && session != "" {
		if binding.state != "" {
			req = req.WithContext(context.WithValue(req.Context(), turnState{}, binding.state))
		}
		if observer != nil {
			req = req.WithContext(context.WithValue(req.Context(), discoveryObserver{}, observer))
		}
		req = req.WithContext(context.WithValue(req.Context(), turnParent{}, binding.parent))
	}
	p.gate.Unlock()
	defer func() {
		p.gate.Lock()
		if !background {
			p.requests--
		}
		p.gate.Unlock()
	}()

	if p.registry.path != "" && req.URL.Path == p.registry.path {
		p.registerPi(w, req)
		return
	}
	if post, found := p.posts.Load(req.URL.Path); found {
		if req.Method != "POST" {
			w.WriteHeader(405)
			return
		}
		p.handleMCP(w, req, post.(destination))
		return
	}
	if dest, ok := p.routes[req.URL.Path]; ok {
		p.handleMCP(w, req, dest)
		return
	}
	if p.route.config.Engine == "hermes" {
		prefix := "/" + p.key
		if req.Host != p.host || req.Header.Values("Origin") != nil || !strings.HasPrefix(req.URL.Path, prefix+"/v1/") || req.URL.RawQuery != "" || p.route.model == "" {
			w.WriteHeader(403)
			return
		}
		path := strings.TrimPrefix(req.URL.Path, prefix)
		if path == "/v1/chat/completions" {
			hints := req.Header.Values("X-AIDev-Hermes-Session")
			if len(hints) != 1 || hints[0] == "" || p.hermes == nil || !p.hermes.matchesSession(session, hints[0]) {
				w.WriteHeader(403)
				return
			}
		}
		req.URL.Path = path
	} else if p.route.model == "" || req.Header.Get("Authorization") != "Bearer "+p.key {
		w.WriteHeader(http.StatusForbidden)
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	if req.Method == "GET" && req.URL.Path == "/v1/models" {
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(object{"object": "list", "data": []object{{"id": p.route.model, "object": "model"}}})
		return
	}
	if req.Method != "POST" || req.URL.Path != "/v1/chat/completions" {
		w.WriteHeader(http.StatusNotFound)
		return
	}
	if session == "" {
		if p.route.config.Engine == "openclaw" {
			w.WriteHeader(400)
			return
		}
		w.WriteHeader(http.StatusForbidden)
		return
	}
	var hint string
	for _, name := range []string{"X-Opencode-Session-Id", "X-AIDev-Runtime-Session"} {
		for _, v := range req.Header.Values(name) {
			if v == "" || hint != "" && hint != v {
				w.WriteHeader(400)
				return
			}
			hint = v
		}
	}
	if hint != "" && hint != session {
		if p.route.config.Engine != "opencode" || len(req.Header.Values("X-AIDev-Runtime-Session")) > 0 {
			w.WriteHeader(400)
			return
		}
		// A native child may use this turn's capability, but not the ACP
		// parent's trace or attachment directory.
		framework = ""
		req = req.WithContext(context.WithValue(req.Context(), turnParent{}, ""))
	}
	var body object
	d := json.NewDecoder(http.MaxBytesReader(w, req.Body, 16<<20))
	d.UseNumber()
	if d.Decode(&body) != nil || d.Decode(new(any)) != io.EOF {
		w.WriteHeader(http.StatusBadRequest)
		return
	}
	r := p.route
	provider := "bkaidev"
	if r.config.Provider != "" {
		provider = r.config.Provider
	}
	if body["model"] != r.model && body["model"] != provider+"/"+r.model {
		w.WriteHeader(http.StatusForbidden)
		return
	}
	applyFramework(body, framework)
	delete(body, "fallback_model")
	if r.temperature != nil {
		body["temperature"] = r.temperature
	}
	if r.maxTokens != nil {
		delete(body, "max_completion_tokens")
		body["max_tokens"] = r.maxTokens
	}
	tools, err := p.hermesTools(req.Context(), body, session)
	if err != nil {
		w.WriteHeader(502)
		return
	}
	if tools != nil {
		tools.update = update
	}
	p.forward(w, req.Context(), body, selected, observer, binding.capture, tools)
}

func transportFailure(err error) bool {
	var dns *net.DNSError
	if errors.As(err, &dns) {
		return true
	}
	var op *net.OpError
	if errors.As(err, &op) && op.Op == "dial" {
		return true
	}
	var timeout net.Error
	return errors.As(err, &timeout) && timeout.Timeout()
}

func (p *ModelProxy) forward(w http.ResponseWriter, ctx context.Context, body object, selected string, observer func([]object), capture bool, tools *hermesTools) {
	r := p.route
	model := r.model
	canSwitch := r.fallback != "" || (r.config.Version == "draft" && r.config.Generation > 0)
	if selected != "" {
		model = selected
		canSwitch = false
	}
	obs := observeModel(ctx, r.config.Engine, model, observer)
	if obs != nil {
		obs.requestMetadata(body)
	}
	if obs != nil && capture {
		obs.captureInput(body)
	}
	defer func() { obs.finish() }()
	for attempt := 0; attempt < 2; attempt++ {
		if ctx.Err() != nil {
			return
		}
		attemptCtx := obs.begin(ctx, model, canSwitch)
		// A TLS handshake failure is a connection failure only before the
		// request acquired a connection. Never relax verification on retry.
		var handshakeFailed, acquired uint32
		if canSwitch && attempt == 0 {
			attemptCtx = httptrace.WithClientTrace(attemptCtx, &httptrace.ClientTrace{
				TLSHandshakeDone: func(_ tls.ConnectionState, err error) {
					if err != nil {
						atomic.StoreUint32(&handshakeFailed, 1)
					}
				},
				GotConn: func(httptrace.GotConnInfo) { atomic.StoreUint32(&acquired, 1) },
			})
		}
		resp, err := r.request(attemptCtx, p.client, model, body)
		if obs != nil && resp != nil {
			obs.attempt["attributes"].(object)["http.response.status_code"] = resp.StatusCode
			obs.sse = strings.HasPrefix(strings.ToLower(resp.Header.Get("Content-Type")), "text/event-stream")
		}
		var prefix []byte
		var stream io.Reader
		if resp != nil {
			stream = resp.Body
		}
		fallback := transportFailure(err) || err != nil && atomic.LoadUint32(&handshakeFailed) != 0 && atomic.LoadUint32(&acquired) == 0
		if err == nil && canSwitch && attempt == 0 && candidate(resp.StatusCode) {
			prefix, err = io.ReadAll(io.LimitReader(resp.Body, 16385))
			fallback = err == nil && retryable(resp.StatusCode, prefix)
		} else if err == nil && canSwitch && attempt == 0 && resp.StatusCode/100 == 2 {
			// Keep any first bytes, even if Read returned data and an error together.
			buffered := bufio.NewReader(resp.Body)
			stream = buffered
			_, err = buffered.Peek(1)
			if err == io.EOF {
				err = nil
			}
			fallback = transportFailure(err)
		}
		if canSwitch && attempt == 0 && fallback && ctx.Err() == nil {
			if next := r.resolve(ctx, p.client, body); next != "" {
				if resp != nil {
					resp.Body.Close()
				}
				obs.fallback(next)
				model = next
				continue
			}
		}
		if resp != nil {
			defer resp.Body.Close()
		}
		if err != nil {
			w.WriteHeader(http.StatusBadGateway)
			return
		}
		if tools != nil && resp.StatusCode == 200 {
			sse := strings.HasPrefix(strings.ToLower(resp.Header.Get("Content-Type")), "text/event-stream")
			msg, remaining, e := hermesResponse(stream, sse)
			if e != nil {
				w.WriteHeader(http.StatusBadGateway)
				return
			}
			if msg != nil && obs != nil {
				obs.chunk(remaining)
				obs.ok = true
				obs.root["attributes"].(object)["http.response.status_code"] = resp.StatusCode
				obs.finish()
				obs = nil
			}
			again, e := tools.execute(ctx, p, body, msg)
			if e != nil {
				w.WriteHeader(http.StatusBadGateway)
				return
			}
			if again {
				resp.Body.Close()
				p.forward(w, ctx, body, model, observer, capture, tools)
				return
			}
			stream = bytes.NewReader(remaining)
		}
		for _, k := range []string{"Content-Type", "Retry-After"} {
			if value := resp.Header.Get(k); value != "" {
				w.Header().Set(k, value)
			}
		}
		w.WriteHeader(resp.StatusCode)
		// Once downstream headers are committed a truncated stream must stay
		// truncated. Never replay a request after emitting assistant output.
		reader := io.MultiReader(bytes.NewReader(prefix), stream)
		buf := make([]byte, 32<<10)
		for {
			n, readErr := reader.Read(buf)
			if n > 0 {
				obs.chunk(buf[:n])
				if _, err = w.Write(buf[:n]); err != nil {
					return
				}
				if f, ok := w.(http.Flusher); ok {
					f.Flush()
				}
			}
			if readErr == io.EOF {
				if obs != nil {
					obs.ok = resp.StatusCode/100 == 2
					obs.root["attributes"].(object)["http.response.status_code"] = resp.StatusCode
				}
				return
			}
			if readErr != nil {
				panic(http.ErrAbortHandler)
			}
		}
	}
}

func (p *ModelProxy) prepareOpenCode(s *Snapshot) error {
	cfg, err := readProfile(s.Path, "opencode.json")
	if err != nil {
		return err
	}
	if p.route.model != "" {
		settings := section(section(section(cfg, "providers"), "bkaidev"), "settings")
		settings["baseURL"] = "http://" + p.host + "/v1"
		settings["apiKey"] = p.key
	}
	if err = p.installMCP(cfg); err != nil {

		return err
	}
	runtimeFile := filepath.Join(p.dir, "opencode.json")
	if err = writeJSON(runtimeFile, cfg); err != nil {

		return err
	}
	env := map[string]string{}
	for k, v := range s.Environment {
		env[k] = v
	}
	env["OPENCODE_CONFIG"] = runtimeFile
	env["OPENCODE_CONFIG_DIR"] = p.dir
	env["XDG_CONFIG_HOME"] = p.dir
	c := p.route.config
	if c.Mounted {
		data := filepath.Join(c.Root, "opencode-data")
		if c.Persistent() {
			data = filepath.Join(c.StateRoot(), "data")
		}
		for key, path := range map[string]string{"XDG_DATA_HOME": data, "XDG_CACHE_HOME": filepath.Join(c.Root, "opencode-cache"), "TMPDIR": filepath.Join(c.Root, "opencode-tmp")} {
			if err := engineDir(path); err != nil {
				return err
			}
			env[key] = path
		}
		if err := isolation.ReadOnly(p.dir); err != nil {
			return err
		}
	}
	s.Environment = env
	return nil
}

func (p *ModelProxy) GatewayListener() net.Listener { return p.listener }

func (p *ModelProxy) ObserveHermesTools(update func(object) error) {
	p.gate.Lock()
	defer p.gate.Unlock()
	p.hermesUpdate = update
}
