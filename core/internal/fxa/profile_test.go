package fxa

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/dela3/dela3-vpn/core/internal/controlplane"
)

func useProfileServer(t *testing.T, handler http.HandlerFunc) {
	t.Helper()
	srv := httptest.NewServer(handler)
	t.Cleanup(srv.Close)
	previousEndpoint := profileEndpoint
	profileEndpoint = srv.URL + "/v1/profile"
	t.Cleanup(func() { profileEndpoint = previousEndpoint })
	previousTransport := controlplane.Transport()
	controlplane.SetTransport(http.DefaultTransport)
	t.Cleanup(func() { controlplane.SetTransport(previousTransport) })
}

func TestFetchProfileParsesDisplayNameAndAvatar(t *testing.T) {
	useProfileServer(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != "/v1/profile" {
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
		}
		if got := r.Header.Get("Authorization"); got != "Bearer profile-token" {
			t.Errorf("Authorization = %q", got)
		}
		if !strings.Contains(r.Header.Get("User-Agent"), "Firefox/") {
			t.Errorf("User-Agent = %q, want Firefox", r.Header.Get("User-Agent"))
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"uid":"abc","displayName":"Ada Lovelace","avatar":"https://cdn.example/avatar.png","avatarDefault":false}`))
	})

	profile, err := FetchProfile(context.Background(), "profile-token")
	if err != nil {
		t.Fatal(err)
	}
	if profile.UID != "abc" || profile.DisplayName != "Ada Lovelace" || profile.Avatar != "https://cdn.example/avatar.png" || profile.AvatarDefault {
		t.Fatalf("unexpected profile %+v", profile)
	}
}

func TestFetchProfileReportsDefaultAvatar(t *testing.T) {
	useProfileServer(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"displayName":"Grace","avatar":"https://cdn.example/default.png","avatarDefault":true}`))
	})
	profile, err := FetchProfile(context.Background(), "token")
	if err != nil {
		t.Fatal(err)
	}
	if profile.DisplayName != "Grace" || !profile.AvatarDefault {
		t.Fatalf("unexpected profile %+v", profile)
	}
}

func TestFetchProfileErrors(t *testing.T) {
	t.Run("unauthorized", func(t *testing.T) {
		useProfileServer(t, func(w http.ResponseWriter, r *http.Request) {
			http.Error(w, `{"code":401,"errno":110,"message":"Invalid token"}`, http.StatusUnauthorized)
		})
		_, err := FetchProfile(context.Background(), "bad-token")
		if err == nil || !errors.Is(err, ErrReauthRequired) {
			t.Fatalf("expected ErrReauthRequired, got %v", err)
		}
	})

	t.Run("server error", func(t *testing.T) {
		useProfileServer(t, func(w http.ResponseWriter, r *http.Request) {
			http.Error(w, "boom", http.StatusServiceUnavailable)
		})
		if _, err := FetchProfile(context.Background(), "token"); err == nil {
			t.Fatal("expected an error")
		}
	})

	t.Run("malformed json", func(t *testing.T) {
		useProfileServer(t, func(w http.ResponseWriter, r *http.Request) {
			_, _ = w.Write([]byte("not json"))
		})
		if _, err := FetchProfile(context.Background(), "token"); err == nil {
			t.Fatal("expected a parse error")
		}
	})

	t.Run("empty token", func(t *testing.T) {
		if _, err := FetchProfile(context.Background(), ""); err == nil {
			t.Fatal("expected an error without a token")
		}
	})
}
