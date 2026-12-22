import React, { useEffect, useState } from 'react';

interface UserAvatarProps {
  src?: string | null;
  alt: string;
  fallback: React.ReactNode;
  imgClassName?: string;
  fallbackClassName?: string;
}

/**
 * Renders a user avatar image and falls back gracefully to initials/placeholder
 * when no URL is present or if the remote image fails to load.
 */
const UserAvatar: React.FC<UserAvatarProps> = ({
  src,
  alt,
  fallback,
  imgClassName = 'h-full w-full object-cover',
  fallbackClassName = 'flex h-full w-full items-center justify-center',
}) => {
  const [hasError, setHasError] = useState(false);

  useEffect(() => {
    setHasError(false);
  }, [src]);

  if (src && !hasError) {
    return (
      <img
        src={src}
        alt={alt}
        className={imgClassName}
        onError={() => setHasError(true)}
      />
    );
  }

  return <div className={fallbackClassName}>{fallback}</div>;
};

export default UserAvatar;
