package service

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/dela3/dela3-vpn/core/internal/accounts"
)

func enableProfileFetching(t *testing.T) {
	t.Helper()
	profileFetching.Store(true)
	t.Cleanup(func() { profileFetching.Store(false) })
}

func waitProfileIdle(t *testing.T, d *Daemon) {
	t.Helper()
	waitForCondition(t, 5*time.Second, func() bool {
		d.profiles.mu.Lock()
		defer d.profiles.mu.Unlock()
		return len(d.profiles.inflight) == 0
	})
}

func TestAccountsExposeProfileNameAndCachedAvatar(t *testing.T) {
	d := newTestDaemon(t)
	id := addTestAccount(t, d, "user")
	enableProfileFetching(t)

	var avatarRequests int
	avatarData := []byte("\x89PNG\r\n\x1a\navatar-image-bytes")
	setCoreControlPlane(t, func(r *http.Request) (*http.Response, error) {
		switch {
		case r.URL.Host == "profile.accounts.firefox.com" && r.URL.Path == "/v1/profile":
			if r.Method != http.MethodGet || r.Header.Get("Authorization") != "Bearer access-user" {
				return nil, fmt.Errorf("unexpected profile request %s %s", r.Method, r.Header.Get("Authorization"))
			}
			return coreResponse(r, http.StatusOK, `{"uid":"u","displayName":"Ada Lovelace","avatar":"https://avatar.example/pic.png?token=secret","avatarDefault":false}`, nil), nil
		case r.URL.Host == "avatar.example" && r.URL.Path == "/pic.png":
			avatarRequests++
			if r.Header.Get("Authorization") != "" {
				return nil, fmt.Errorf("avatar request must not carry the OAuth token")
			}
			h := make(http.Header)
			h.Set("Content-Type", "image/png")
			return coreResponse(r, http.StatusOK, string(avatarData), h), nil
		}
		return nil, fmt.Errorf("unexpected request %s %s", r.Method, r.URL.Host+r.URL.Path)
	})

	c := newDashboardClient(t, d)
	type accountsBody struct {
		Accounts []AccountView `json:"accounts"`
	}
	rec := c.do(http.MethodGet, "/api/accounts", nil)
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /api/accounts: %d %s", rec.Code, rec.Body)
	}
	first := decodeBody[accountsBody](t, rec).Accounts[0]
	if first.Name != "user@example.com" || first.HasAvatar || first.AvatarURL != "" {
		t.Fatalf("initial view %+v", first)
	}
	// Both fields must be present on the wire even when empty or false.
	var raw struct {
		Accounts []map[string]any `json:"accounts"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &raw); err != nil {
		t.Fatal(err)
	}
	if _, ok := raw.Accounts[0]["has_avatar"]; !ok {
		t.Fatal("account JSON is missing has_avatar")
	}
	if _, ok := raw.Accounts[0]["avatar_url"]; !ok {
		t.Fatal("account JSON is missing avatar_url")
	}

	waitForCondition(t, 5*time.Second, func() bool {
		acc, err := d.store.Get(id)
		return err == nil && acc.DisplayName == "Ada Lovelace" && acc.HasAvatar()
	})
	acc, err := d.store.Get(id)
	if err != nil {
		t.Fatal(err)
	}
	if acc.AvatarCached == false || acc.AvatarVersion == "" || acc.AvatarContentType != "image/png" {
		t.Fatalf("stored avatar metadata %+v", acc)
	}
	if avatarRequests != 1 {
		t.Fatalf("avatar downloads = %d, want 1", avatarRequests)
	}

	got := decodeBody[accountsBody](t, c.do(http.MethodGet, "/api/accounts", nil)).Accounts[0]
	wantURL := "/api/accounts/" + id + "/avatar?v=" + acc.AvatarVersion
	if got.Name != "Ada Lovelace" || !got.HasAvatar || got.AvatarURL != wantURL {
		t.Fatalf("account view %+v, want avatar_url %q", got, wantURL)
	}

	rec = c.do(http.MethodGet, got.AvatarURL, nil)
	if rec.Code != http.StatusOK {
		t.Fatalf("GET avatar: %d %s", rec.Code, rec.Body)
	}
	if rec.Header().Get("Content-Type") != "image/png" {
		t.Fatalf("avatar Content-Type = %q", rec.Header().Get("Content-Type"))
	}
	if rec.Header().Get("Cache-Control") != "no-cache" {
		t.Fatalf("avatar Cache-Control = %q", rec.Header().Get("Cache-Control"))
	}
	if rec.Body.String() != string(avatarData) {
		t.Fatalf("avatar body = %q", rec.Body.Bytes())
	}

	// Refreshing the profile with the same avatar URL reuses the cache.
	d.requestProfile(id, true)
	waitProfileIdle(t, d)
	if avatarRequests != 1 {
		t.Fatalf("same avatar URL downloaded again: %d requests", avatarRequests)
	}
}

func TestProfileDefaultAvatarIsSkippedAndFailuresAreSilent(t *testing.T) {
	t.Run("default avatar", func(t *testing.T) {
		d := newTestDaemon(t)
		id := addTestAccount(t, d, "grace")
		enableProfileFetching(t)
		setCoreControlPlane(t, func(r *http.Request) (*http.Response, error) {
			if r.URL.Host == "profile.accounts.firefox.com" && r.URL.Path == "/v1/profile" {
				return coreResponse(r, http.StatusOK, `{"displayName":"Grace Hopper","avatar":"https://avatar.example/default.png","avatarDefault":true}`, nil), nil
			}
			return nil, fmt.Errorf("unexpected request %s %s", r.Method, r.URL.Host+r.URL.Path)
		})

		d.requestProfile(id, true)
		waitProfileIdle(t, d)
		acc, err := d.store.Get(id)
		if err != nil {
			t.Fatal(err)
		}
		if acc.DisplayName != "Grace Hopper" || acc.AvatarURL != "" || acc.HasAvatar() {
			t.Fatalf("default avatar was stored: %+v", acc)
		}
		c := newDashboardClient(t, d)
		body := decodeBody[struct {
			Accounts []AccountView `json:"accounts"`
		}](t, c.do(http.MethodGet, "/api/accounts", nil))
		if body.Accounts[0].Name != "Grace Hopper" || body.Accounts[0].HasAvatar || body.Accounts[0].AvatarURL != "" {
			t.Fatalf("view with default avatar: %+v", body.Accounts[0])
		}
		if rec := c.do(http.MethodGet, "/api/accounts/"+id+"/avatar", nil); rec.Code != http.StatusNotFound {
			t.Fatalf("avatar of default profile: %d %s", rec.Code, rec.Body)
		}
	})

	t.Run("profile failure", func(t *testing.T) {
		d := newTestDaemon(t)
		id := addTestAccount(t, d, "fail")
		enableProfileFetching(t)
		setCoreControlPlane(t, func(r *http.Request) (*http.Response, error) {
			return coreResponse(r, http.StatusUnauthorized, `{"errno":110}`, nil), nil
		})
		c := newDashboardClient(t, d)
		if rec := c.do(http.MethodGet, "/api/accounts", nil); rec.Code != http.StatusOK {
			t.Fatalf("account list failed after profile error: %d %s", rec.Code, rec.Body)
		}
		waitProfileIdle(t, d)
		acc, err := d.store.Get(id)
		if err != nil {
			t.Fatal(err)
		}
		if acc.Status != accounts.StatusReady || !acc.ProfileFetchedAt.IsZero() || acc.HasAvatar() {
			t.Fatalf("profile failure changed the account: %+v", acc)
		}
		if rec := c.do(http.MethodGet, "/api/status", nil); rec.Code != http.StatusOK {
			t.Fatalf("status failed after profile error: %d %s", rec.Code, rec.Body)
		}
	})

	t.Run("invalid avatar response", func(t *testing.T) {
		d := newTestDaemon(t)
		id := addTestAccount(t, d, "notimage")
		enableProfileFetching(t)
		setCoreControlPlane(t, func(r *http.Request) (*http.Response, error) {
			switch r.URL.Host {
			case "profile.accounts.firefox.com":
				return coreResponse(r, http.StatusOK, `{"displayName":"Not Image","avatar":"https://avatar.example/notimage","avatarDefault":false}`, nil), nil
			case "avatar.example":
				h := make(http.Header)
				h.Set("Content-Type", "text/html")
				return coreResponse(r, http.StatusOK, "<html>nope</html>", h), nil
			}
			return nil, fmt.Errorf("unexpected request %s", r.URL.Host)
		})
		d.requestProfile(id, true)
		waitProfileIdle(t, d)
		acc, err := d.store.Get(id)
		if err != nil {
			t.Fatal(err)
		}
		if acc.HasAvatar() || acc.AvatarContentType != "" {
			t.Fatalf("non-image avatar was cached: %+v", acc)
		}
		if acc.DisplayName != "Not Image" {
			t.Fatalf("display name was not kept: %+v", acc)
		}
	})
}

func TestAvatarRouteAuthAndMissingAvatar(t *testing.T) {
	d := newTestDaemon(t)
	id := addTestAccount(t, d, "auth")
	avatarData := []byte("image-bytes")
	if err := d.store.SaveProfile(id, "Auth User", "https://avatar.example/a.png", time.Now()); err != nil {
		t.Fatal(err)
	}
	if _, err := d.store.SaveAvatar(id, avatarData, "image/jpeg"); err != nil {
		t.Fatal(err)
	}
	noAvatarID := addTestAccount(t, d, "noavatar")

	cfg := d.config()
	cfg.Dashboard.Username = "admin"
	password := "correct horse"
	if _, err := d.updateSettings(cfg, &password); err != nil {
		t.Fatal(err)
	}
	c := newDashboardClient(t, d)
	c.host = "vpn.lan:10820"

	if rec := c.do(http.MethodGet, "/api/accounts/"+id+"/avatar", nil); rec.Code != http.StatusUnauthorized {
		t.Fatalf("avatar route without login: %d %s", rec.Code, rec.Body)
	}
	rec := c.do(http.MethodPost, "/api/session", map[string]string{"username": "admin", "password": password})
	if rec.Code != http.StatusOK {
		t.Fatalf("login: %d %s", rec.Code, rec.Body)
	}
	for _, cookie := range rec.Result().Cookies() {
		if cookie.Name == sessionCookieName {
			c.cookie = cookie
		}
	}
	if c.cookie == nil {
		t.Fatal("login returned no session cookie")
	}

	rec = c.do(http.MethodGet, "/api/accounts/"+id+"/avatar", nil)
	if rec.Code != http.StatusOK || rec.Body.String() != string(avatarData) {
		t.Fatalf("avatar with session: %d %q", rec.Code, rec.Body.Bytes())
	}
	if rec.Header().Get("Content-Type") != "image/jpeg" || rec.Header().Get("Cache-Control") != "no-cache" {
		t.Fatalf("avatar headers: %q %q", rec.Header().Get("Content-Type"), rec.Header().Get("Cache-Control"))
	}

	for _, path := range []string{"/api/accounts/" + noAvatarID + "/avatar", "/api/accounts/missing/avatar"} {
		rec = c.do(http.MethodGet, path, nil)
		if rec.Code != http.StatusNotFound {
			t.Fatalf("%s: got %d %s, want 404", path, rec.Code, rec.Body)
		}
		if !strings.Contains(rec.Header().Get("Content-Type"), "application/json") {
			t.Fatalf("%s: Content-Type = %q, want JSON", path, rec.Header().Get("Content-Type"))
		}
		var body map[string]string
		if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil || body["error"] == "" {
			t.Fatalf("%s: error body %q", path, rec.Body.String())
		}
	}

	// The local token also opens the avatar route, as it does the rest of
	// the API.
	d.localToken = "local-test-token"
	req := httptest.NewRequest(http.MethodGet, "/api/accounts/"+id+"/avatar", nil)
	req.Host = "vpn.lan:10820"
	req.Header.Set(localTokenHeader, d.localToken)
	rec = httptest.NewRecorder()
	c.handler.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK || rec.Body.String() != string(avatarData) {
		t.Fatalf("avatar with local token: %d %q", rec.Code, rec.Body.Bytes())
	}
}

func TestAvatarEndpointTriggersLazyProfileFetch(t *testing.T) {
	d := newTestDaemon(t)
	id := addTestAccount(t, d, "lazy")
	enableProfileFetching(t)
	avatarData := []byte("lazy-avatar")
	setCoreControlPlane(t, func(r *http.Request) (*http.Response, error) {
		switch r.URL.Host {
		case "profile.accounts.firefox.com":
			return coreResponse(r, http.StatusOK, `{"displayName":"Lazy User","avatar":"https://avatar.example/lazy.png","avatarDefault":false}`, nil), nil
		case "avatar.example":
			h := make(http.Header)
			h.Set("Content-Type", "image/webp")
			return coreResponse(r, http.StatusOK, string(avatarData), h), nil
		}
		return nil, fmt.Errorf("unexpected request %s", r.URL.Host)
	})
	c := newDashboardClient(t, d)
	if rec := c.do(http.MethodGet, "/api/accounts/"+id+"/avatar", nil); rec.Code != http.StatusNotFound {
		t.Fatalf("first avatar request: %d %s", rec.Code, rec.Body)
	}
	waitForCondition(t, 5*time.Second, func() bool {
		acc, err := d.store.Get(id)
		return err == nil && acc.HasAvatar()
	})
	rec := c.do(http.MethodGet, "/api/accounts/"+id+"/avatar", nil)
	if rec.Code != http.StatusOK || rec.Body.String() != string(avatarData) {
		t.Fatalf("avatar after lazy fetch: %d %q", rec.Code, rec.Body.Bytes())
	}
	if rec.Header().Get("Content-Type") != "image/webp" {
		t.Fatalf("Content-Type = %q", rec.Header().Get("Content-Type"))
	}
}
