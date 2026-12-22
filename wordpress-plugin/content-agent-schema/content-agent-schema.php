<?php
/**
 * Plugin Name: Content Agent Schema Fixes
 * Description: Small corrections to the structured data Rank Math prints: readable names, and no links to a local test address. Adds no schema of its own.
 * Version:     1.0.0
 * Requires PHP: 7.4
 * License:     GPL-2.0-or-later
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Rank Math escapes some names twice, so Google reads "Grounds &#038; Procedure".
 * JSON has its own escaping: the text itself must be plain.
 */
function content_agent_schema_plain( $value, $key = '' ) {
	if ( is_array( $value ) ) {
		foreach ( $value as $k => $v ) {
			$value[ $k ] = content_agent_schema_plain( $v, $k );
		}
		return $value;
	}
	if ( is_string( $value ) && in_array( $key, array( 'name', 'headline', 'description', 'caption', 'keywords' ), true ) ) {
		// strip_tags: decoding must never turn escaped text into markup.
		return wp_strip_all_tags( html_entity_decode( $value, ENT_QUOTES | ENT_HTML5, 'UTF-8' ) );
	}
	return $value;
}

/** Remove "same as" links to a local copy of the site (left in a user's Website field). */
function content_agent_schema_public_links( $links ) {
	return array_values(
		array_filter(
			(array) $links,
			static function ( $link ) {
				$host = is_string( $link ) ? (string) wp_parse_url( $link, PHP_URL_HOST ) : '';
				return '' !== $host && ! preg_match( '/^(localhost|127\.0\.0\.1)$|\.(local|test)$/i', $host );
			}
		)
	);
}

add_filter(
	'rank_math/json_ld',
	static function ( $data, $jsonld ) {
		if ( ! is_array( $data ) || ! is_singular( 'post' ) ) {
			return $data;
		}
		$data = content_agent_schema_plain( $data );
		foreach ( $data as $key => $entity ) {
			if ( ! is_array( $entity ) || empty( $entity['sameAs'] ) ) {
				continue;
			}
			$links = content_agent_schema_public_links( $entity['sameAs'] );
			if ( $links ) {
				$data[ $key ]['sameAs'] = $links;
			} else {
				unset( $data[ $key ]['sameAs'] );
			}
		}
		return $data;
	},
	99,
	2
);
