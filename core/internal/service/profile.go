package service

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/dela3/dela3-vpn/core/internal/accounts"
	"github.com/dela3/dela3-vpn/core/internal/controlplane"
	"github.com/dela3/dela3-vpn/core/internal/fxa"
	"github.com/dela3/dela3-vpn/core/internal/logx"
	"github.com/dela3/dela3-vpn/core/internal/proxy"
)

const (
	// profileRequestTimeout bounds one background profile fetch (profile
	// JSON plus avatar image).
	profileRequestTimeout = 30 * time.Second
	// profileRetryInterval spaces retries after a failed background fetch.
	profileRetryInterval = 5 * time.Minute
)

// profileFetching enables background Firefox Accounts profile and avatar
// fetches; tests turn it off so no request outlives their fixture.
var profileFetching = func() *atomic.Bool {
	var b atomic.Bool
	b.Store(true)
	return &b
}()

// profileSync dedupes background profile fetches and spaces retries after
// failures.
type profileSync struct {
	mu         sync.Mutex
	inflight   map[string]bool
	retryAfter map[string]time.Time
}

// requestProfile starts a background fetch of the account's Firefox
// Accounts profile when it is missing or force is set. It never blocks the
// caller and failures are silent.
func (d *Daemon) requestProfile(id string, force bool) {
	if !profileFetching.Load() || d.store == nil || d.pool == nil || id == "" {
		return
	}
	d.profiles.mu.Lock()
	if d.profiles.inflight == nil {
		d.profiles.inflight = make(map[string]bool)
		d.profiles.retryAfter = make(map[string]time.Time)
	}
	if d.profiles.inflight[id] {
		d.profiles.mu.Unlock()
		return
	}
	if !force && time.Now().Before(d.profiles.retryAfter[id]) {
		d.profiles.mu.Unlock()
		return
	}
	d.profiles.inflight[id] = true
	d.profiles.mu.Unlock()
	go d.fetchProfile(id, force)
}

// needsProfile reports whether the account is missing its profile or the
// avatar image for a known custom avatar URL.
func needsProfile(acc accounts.Account) bool {
	if acc.ProfileFetchedAt.IsZero() {
		return true
	}
	return acc.AvatarURL != "" && !acc.HasAvatar()
}

// fetchProfile runs one background profile fetch for the account. Failures
// leave the account and its proxy status untouched.
func (d *Daemon) fetchProfile(id string, force bool) (err error) {
	var acc accounts.Account
	defer func() {
		d.profiles.mu.Lock()
		delete(d.profiles.inflight, id)
		if err != nil {
			d.profiles.retryAfter[id] = time.Now().Add(profileRetryInterval)
		} else {
			delete(d.profiles.retryAfter, id)
		}
		d.profiles.mu.Unlock()
		if err != nil && acc.ID != "" {
			logx.Debug("account profile fetch failed account=%s err=%s", logx.Email(acc.Name()), logx.Err(err))
		}
	}()

	acc, err = d.store.Get(id)
	if err != nil {
		return err
	}
	if !force && !needsProfile(acc) {
		return nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), profileRequestTimeout)
	defer cancel()
	auth, err := d.pool.AuthFor(acc)
	if err != nil {
		return err
	}
	auth, err = proxy.FreshRuntimeAuth(ctx, auth)
	if err != nil {
		return err
	}
	profile, err := fxa.FetchProfile(ctx, auth.Token.AccessToken)
	if err != nil {
		return err
	}

	displayName := strings.TrimSpace(profile.DisplayName)
	avatarURL := ""
	if !profile.AvatarDefault {
		avatarURL = strings.TrimSpace(profile.Avatar)
	}
	now := time.Now()
	if avatarURL == "" {
		if err = d.store.SaveProfile(id, displayName, "", now); err != nil {
			return err
		}
		return nil
	}
	sameAvatar := avatarURL == acc.AvatarURL && acc.HasAvatar()
	if err = d.store.SaveProfile(id, displayName, avatarURL, now); err != nil {
		return err
	}
	if sameAvatar {
		return nil
	}
	data, contentType, err := downloadAvatar(ctx, avatarURL)
	if err != nil {
		return err
	}
	if _, err = d.store.SaveAvatar(id, data, contentType); err != nil {
		return err
	}
	return nil
}

// downloadAvatar fetches an avatar image, requiring an image/* Content-Type
// and capping the size. The OAuth token is never sent to the avatar host.
func downloadAvatar(ctx context.Context, rawURL string) ([]byte, string, error) {
	u, err := url.Parse(rawURL)
	if err != nil || (u.Scheme != "https" && u.Scheme != "http") || u.Host == "" {
		return nil, "", errors.New("avatar URL is not usable")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return nil, "", errors.New("avatar URL is not usable")
	}
	controlplane.ApplyFirefoxHeaders(req)
	req.Header.Set("Accept", "image/*")
	resp, err := controlplane.Do(req)
	if err != nil {
		return nil, "", fmt.Errorf("avatar request failed: %w", stripURLError(err))
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))
		return nil, "", fmt.Errorf("avatar server answered HTTP %d", resp.StatusCode)
	}
	contentType, ok := accounts.ImageContentType(resp.Header.Get("Content-Type"))
	if !ok {
		return nil, "", errors.New("avatar response is not an image")
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, accounts.MaxAvatarBytes+1))
	if err != nil {
		return nil, "", fmt.Errorf("reading avatar: %w", stripURLError(err))
	}
	if len(data) > accounts.MaxAvatarBytes {
		return nil, "", errors.New("avatar image is too large")
	}
	if len(data) == 0 {
		return nil, "", errors.New("avatar image is empty")
	}
	return data, contentType, nil
}

// stripURLError drops net/url wrappers, whose text includes the full URL
// with any query string, so errors never log the avatar address.
func stripURLError(err error) error {
	for {
		var urlErr *url.Error
		if !errors.As(err, &urlErr) {
			return err
		}
		if urlErr.Err == nil {
			return errors.New("request failed")
		}
		err = urlErr.Err
	}
}
