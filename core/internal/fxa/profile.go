package fxa

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"

	"github.com/dela3/dela3-vpn/core/internal/controlplane"
)

// profileEndpoint is the Firefox Accounts profile API, which returns the
// display name and avatar URL for an OAuth access token carrying the
// "profile" scope. It is a variable so tests can point it at a local server.
var profileEndpoint = "https://profile.accounts.firefox.com/v1/profile"

// maxProfileResponseBytes caps the small profile JSON.
const maxProfileResponseBytes = 64 << 10

// Profile is the public profile of a Firefox Account.
type Profile struct {
	UID           string `json:"uid"`
	DisplayName   string `json:"displayName"`
	Avatar        string `json:"avatar"`
	AvatarDefault bool   `json:"avatarDefault"`
}

// FetchProfile reads the account's display name and avatar from Firefox
// Accounts. accessToken must carry the "profile" scope.
func FetchProfile(ctx context.Context, accessToken string) (*Profile, error) {
	if accessToken == "" {
		return nil, fmt.Errorf("%w: no access token", ErrReauthRequired)
	}
	resp, err := fxaDo(ctx, func() (*http.Request, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, profileEndpoint, nil)
		if err != nil {
			return nil, fmt.Errorf("creating profile request: %w", err)
		}
		req.Header.Set("Authorization", "Bearer "+accessToken)
		controlplane.ApplyFirefoxHeaders(req)
		req.Header.Set("Accept", "application/json")
		return req, nil
	})
	if err != nil {
		return nil, fmt.Errorf("profile request: %w", err)
	}
	defer resp.Body.Close()

	data, err := io.ReadAll(io.LimitReader(resp.Body, maxProfileResponseBytes+1))
	if err != nil {
		return nil, fmt.Errorf("reading profile response: %w", err)
	}
	if resp.StatusCode != http.StatusOK {
		return nil, newFxaAPIError(resp.StatusCode, data)
	}
	if len(data) > maxProfileResponseBytes {
		return nil, errors.New("profile response is too large")
	}
	var profile Profile
	if err := json.Unmarshal(data, &profile); err != nil {
		return nil, fmt.Errorf("parsing profile response: %w", err)
	}
	return &profile, nil
}
