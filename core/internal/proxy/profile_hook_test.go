package proxy

import (
	"context"
	"fmt"
	"net/http"
	"testing"
	"time"

	"github.com/dela3/dela3-vpn/core/internal/fxa"
)

func TestAccountPoolNotifiesAfterTokenRefreshIsSaved(t *testing.T) {
	pool, accs := newTestAccountPool(t, "a")
	id := accs["a"].ID
	if err := pool.store.SaveCredentials(id, &fxa.SavedTokens{
		AccessToken: "old-access", RefreshToken: "refresh-a", ObtainedAt: time.Now().Add(-48 * time.Hour), ExpiresIn: 3600,
	}); err != nil {
		t.Fatal(err)
	}
	setCoreControlPlane(t, func(r *http.Request) (*http.Response, error) {
		if r.URL.Host == "api.accounts.firefox.com" && r.URL.Path == "/v1/oauth/token" {
			return coreResponse(r, http.StatusOK, `{"access_token":"new-access","refresh_token":"new-refresh","expires_in":3600,"scope":"profile"}`, nil), nil
		}
		return nil, fmt.Errorf("unexpected request %s %s", r.Method, r.URL.Host+r.URL.Path)
	})
	notified := make(chan string, 1)
	pool.SetOnTokensRefreshed(func(accountID string) { notified <- accountID })

	auth, err := pool.AuthFor(accs["a"])
	if err != nil {
		t.Fatal(err)
	}
	refreshed, err := FreshRuntimeAuth(context.Background(), auth)
	if err != nil {
		t.Fatal(err)
	}
	if refreshed.Token.AccessToken != "new-access" {
		t.Fatalf("access token = %q", refreshed.Token.AccessToken)
	}
	select {
	case got := <-notified:
		if got != id {
			t.Fatalf("hook account = %q, want %q", got, id)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("token refresh did not call the hook")
	}
	creds, err := pool.store.Credentials(id)
	if err != nil || creds.AccessToken != "new-access" || creds.RefreshToken != "new-refresh" {
		t.Fatalf("stored credentials = %+v, %v", creds, err)
	}
}
