package accounts

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"mime"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/dela3/dela3-vpn/core/internal/securefile"
)

const (
	avatarFileName = "avatar"
	// MaxAvatarBytes caps a downloaded avatar image.
	MaxAvatarBytes = 512 << 10
)

// ErrNoAvatar reports an account without cached avatar image bytes.
var ErrNoAvatar = errors.New("no avatar")

// ImageContentType validates and normalizes an avatar response's
// Content-Type, accepting image/* only.
func ImageContentType(value string) (string, bool) {
	mediaType, _, err := mime.ParseMediaType(value)
	if err != nil {
		return "", false
	}
	mediaType = strings.ToLower(mediaType)
	if !strings.HasPrefix(mediaType, "image/") {
		return "", false
	}
	return mediaType, true
}

// SaveProfile stores the account's Firefox Accounts display name and
// avatar URL. When the avatar URL changes or is empty, the cached avatar
// image is removed so HasAvatar reports the truth.
func (s *Store) SaveProfile(id, displayName, avatarURL string, fetchedAt time.Time) error {
	if err := validID(id); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	current, err := s.readAccountLocked(id)
	if err != nil {
		return err
	}
	displayName = strings.TrimSpace(displayName)
	avatarURL = strings.TrimSpace(avatarURL)
	avatarChanged := avatarURL != current.AvatarURL
	current.DisplayName = displayName
	current.AvatarURL = avatarURL
	current.ProfileFetchedAt = fetchedAt
	if avatarURL == "" || avatarChanged || !current.AvatarCached {
		current.AvatarContentType, current.AvatarVersion, current.AvatarCached = "", "", false
		if err := os.Remove(filepath.Join(s.dir, id, avatarFileName)); err != nil && !errors.Is(err, os.ErrNotExist) {
			return fmt.Errorf("removing cached avatar of account %s: %w", id, err)
		}
	}
	return s.writeAccountLocked(current)
}

// SaveAvatar writes the avatar image bytes atomically into the account
// directory and records their Content-Type and short version hash.
func (s *Store) SaveAvatar(id string, data []byte, contentType string) (string, error) {
	if err := validID(id); err != nil {
		return "", err
	}
	if len(data) == 0 {
		return "", errors.New("avatar image is empty")
	}
	if len(data) > MaxAvatarBytes {
		return "", fmt.Errorf("avatar image is larger than %d bytes", MaxAvatarBytes)
	}
	mediaType, ok := ImageContentType(contentType)
	if !ok {
		return "", fmt.Errorf("avatar Content-Type %q is not an image", contentType)
	}
	sum := sha256.Sum256(data)
	version := hex.EncodeToString(sum[:6])

	s.mu.Lock()
	defer s.mu.Unlock()
	current, err := s.readAccountLocked(id)
	if err != nil {
		return "", err
	}
	if err := securefile.WritePrivate(filepath.Join(s.dir, id, avatarFileName), data); err != nil {
		return "", fmt.Errorf("writing cached avatar of account %s: %w", id, err)
	}
	current.AvatarContentType = mediaType
	current.AvatarVersion = version
	current.AvatarCached = true
	if err := s.writeAccountLocked(current); err != nil {
		return "", err
	}
	return version, nil
}

// Avatar returns the cached avatar image bytes, Content-Type and version.
func (s *Store) Avatar(id string) (data []byte, contentType, version string, err error) {
	if err := validID(id); err != nil {
		return nil, "", "", ErrNoAvatar
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	current, err := s.readAccountLocked(id)
	if err != nil {
		return nil, "", "", ErrNoAvatar
	}
	if !current.HasAvatar() {
		return nil, "", "", ErrNoAvatar
	}
	data, err = os.ReadFile(filepath.Join(s.dir, id, avatarFileName))
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil, "", "", ErrNoAvatar
		}
		return nil, "", "", fmt.Errorf("reading cached avatar of account %s: %w", id, err)
	}
	if len(data) == 0 {
		return nil, "", "", ErrNoAvatar
	}
	return data, current.AvatarContentType, current.AvatarVersion, nil
}
